#!/usr/bin/env python3
"""Offline NX302J cellular IPv6/APN/recovery alignment candidate.

The candidate only edits an explicitly supplied offline OpenWrt root.  It
refuses the running filesystem root, requires the patched E5 ModemManager
stack and a clean legacy-owner handoff, stages the upstream APN/recovery
assets, aligns network/dhcp/firewall UCI files, and records exact backups for
transactional rollback.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
import time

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
E5 = HERE.parents[2]
OVERLAY = E5 / "openwrt/overlay"
PLUGIN = E5 / "openwrt/luci-app-t551m/root"
PROFILE = "nx302j"
BACKUP_ROOT = "etc/nx-ipv6-align/transactions"

ASSETS = (
    ("usr/libexec/e5-network-recovery",
     "usr/libexec/e5-network-recovery", 0o755),
    ("etc/init.d/e5-network-recovery",
     "etc/init.d/e5-network-recovery", 0o755),
    ("usr/libexec/e5-apn-auto",
     "usr/libexec/e5-apn-auto", 0o755),
    ("etc/init.d/e5-apn-auto",
     "etc/init.d/e5-apn-auto", 0o755),
    ("usr/libexec/unisoc-modem/apn",
     "usr/libexec/unisoc-modem/apn", 0o755),
    ("usr/libexec/unisoc-modem/apn-worker",
     "usr/libexec/unisoc-modem/apn-worker", 0o755),
    ("usr/libexec/unisoc-modem/apn.uc",
     "usr/libexec/unisoc-modem/apn.uc", 0o644),
    ("usr/libexec/unisoc-modem/roaming",
     "usr/libexec/unisoc-modem/roaming", 0o755),
    ("usr/libexec/unisoc-modem/radio-allowed",
     "usr/libexec/unisoc-modem/radio-allowed", 0o755),
)

SERVICE_LINKS = (
    ("etc/rc.d/S96e5-network-recovery", "../init.d/e5-network-recovery"),
    ("etc/rc.d/K10e5-network-recovery", "../init.d/e5-network-recovery"),
    ("etc/rc.d/S96e5-apn-auto", "../init.d/e5-apn-auto"),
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

REQUIRED_PROTO_MARKERS = (
    "proto_modemmanager_init_config",
    "# unisoc-apn-selection:",
    "# unisoc-pdp-connect-retry:",
    "T551M: preserve initial EPS",
)

ROLLBACK_MISMATCH = "modified-since-apply"
_TRANSACTION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", re.ASCII)
_HEADER = re.compile(
    r"^\s*config\s+([A-Za-z0-9_]+)"
    r"(?:\s+(?:'([^']*)'|\"([^\"]*)\"|([^\s#\r\n]+)))?"
)
_KV = re.compile(
    r"^\s*(option|list)\s+([A-Za-z0-9_]+)(?:\s+(.*?))?\s*$"
)
_RC_LINK = re.compile(r"^[SK]\d{2,3}(.+)$", re.ASCII)


class AlignError(ValueError):
    """Invalid candidate state or an unsafe root."""


class PatchBlocked(Exception):
    """A configuration shape cannot be transformed safely."""


@dataclass(frozen=True)
class Section:
    start: int
    end: int
    kind: str
    name: str | None


@dataclass
class Action:
    path: str
    kind: str
    reason: str
    data: bytes | None = None
    mode: int | None = None
    link: str | None = None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _newline(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    return "\n"


def _decode_value(raw: str | None) -> str:
    if raw is None:
        return ""
    raw = raw.rstrip("\r\n").strip()
    if not raw:
        return ""
    quote = raw[0]
    if quote in ("'", '"'):
        end = raw.find(quote, 1)
        return raw[1:end] if end >= 0 else raw[1:]
    if "#" in raw:
        raw = raw.split("#", 1)[0].rstrip()
    return raw


def _decode_list_values(raw: str | None) -> list[str]:
    if raw is None:
        return []
    values = []
    for match in re.finditer(r"'([^']*)'|\"([^\"]*)\"|([^\s#]+)",
                             raw.rstrip("\r\n").strip()):
        values.append(next((group for group in match.groups()
                            if group is not None), ""))
    return values


def _escape_uci(value: str) -> str:
    return value.replace("'", "'\\''")


def _sections(lines: list[str]) -> list[Section]:
    result: list[Section] = []
    current: Section | None = None
    for index, line in enumerate(lines):
        match = _HEADER.match(line)
        if not match:
            continue
        if current is not None:
            result.append(Section(current.start, index,
                                  current.kind, current.name))
        name = next((item for item in match.groups()[1:] if item is not None),
                    None)
        current = Section(index, len(lines), match.group(1), name)
    if current is not None:
        result.append(Section(current.start, len(lines),
                              current.kind, current.name))
    return result


def _named_sections(lines: list[str], kind: str, name: str) -> list[Section]:
    return [item for item in _sections(lines)
            if item.kind == kind and item.name == name]


def _rows(lines: list[str], section: Section):
    for index in range(section.start + 1, section.end):
        match = _KV.match(lines[index])
        if match:
            yield (match.group(1), match.group(2),
                   _decode_value(match.group(3)), index)


def _get_option(lines: list[str], section: Section, key: str) -> str | None:
    for row_kind, row_key, value, _ in _rows(lines, section):
        if row_kind == "option" and row_key == key:
            return value
    return None


def _get_values(lines: list[str], section: Section, key: str) -> list[str]:
    values: list[str] = []
    for index in range(section.start + 1, section.end):
        match = _KV.match(lines[index])
        if not match or match.group(2) != key:
            continue
        values.extend(_decode_list_values(match.group(3)))
    return values


def _one_named(lines: list[str], kind: str, name: str,
               blockers: list[str]) -> Section | None:
    found = _named_sections(lines, kind, name)
    if len(found) > 1:
        blockers.append("duplicate-%s-%s" % (kind, name))
        return None
    return found[0] if found else None


def _insert_at(lines: list[str], section: Section) -> int:
    index = section.end
    while index > section.start + 1 and not lines[index - 1].strip():
        index -= 1
    return index


def _set_option(lines: list[str], kind: str, name: str, key: str,
                value: str, nl: str) -> None:
    section = _named_sections(lines, kind, name)[0]
    matches = [index for row_kind, row_key, _, index in _rows(lines, section)
               if row_kind == "option" and row_key == key]
    rendered = " option %s '%s'%s" % (key, _escape_uci(value), nl)
    if matches:
        lines[matches[0]] = rendered
        for index in reversed(matches[1:]):
            del lines[index]
        return
    section = _named_sections(lines, kind, name)[0]
    lines.insert(_insert_at(lines, section), rendered)


def _delete_key(lines: list[str], kind: str, name: str, key: str) -> None:
    section = _named_sections(lines, kind, name)[0]
    matches = [index for _, row_key, _, index in _rows(lines, section)
               if row_key == key]
    for index in reversed(matches):
        del lines[index]


def _set_list_in_section(lines: list[str], section: Section, key: str,
                         values: list[str], nl: str) -> None:
    matches = [index for _, row_key, _, index in _rows(lines, section)
               if row_key == key]
    for index in reversed(matches):
        del lines[index]
    remaining = Section(section.start, section.end - len(matches),
                        section.kind, section.name)
    at = _insert_at(lines, remaining)
    for value in values:
        lines.insert(at, " list %s '%s'%s" % (key, _escape_uci(value), nl))
        at += 1


def _set_list(lines: list[str], kind: str, name: str, key: str,
              values: list[str], nl: str) -> None:
    section = _named_sections(lines, kind, name)[0]
    _set_list_in_section(lines, section, key, values, nl)


def _delete_section(lines: list[str], section: Section) -> None:
    del lines[section.start:section.end]


def _append_block(lines: list[str], block: str, nl: str) -> None:
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += nl
    if lines and lines[-1].strip():
        lines.append(nl)
    lines.extend(line + nl for line in block.splitlines())


def _legacy_owner_service(name: str) -> bool:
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
    if lowered.endswith(("cell", "atd", "sipa")):
        return True
    return lowered.endswith(("-network-recovery", "-post"))


def _legacy_owner_runtime(name: str) -> bool:
    lowered = name.lower()
    if lowered.startswith("t551m-"):
        return False
    return any(pattern.search(lowered) for pattern in _LEGACY_RUNTIME_PATTERNS)


def patch_network(text: str) -> tuple[str, dict, list[str]]:
    """Convert only the WAN/LAN keys needed by the E5 ModemManager stack."""
    original = text
    lines = text.splitlines(keepends=True)
    nl = _newline(text)
    blockers: list[str] = []
    info: dict = {}

    wan = _one_named(lines, "interface", "wan", blockers)
    lan = _one_named(lines, "interface", "lan", blockers)
    wan6 = _one_named(lines, "interface", "wan6", blockers)
    if not blockers and lan is None:
        blockers.append("missing-network-lan")

    if wan is not None:
        proto = _get_option(lines, wan, "proto")
        device = _get_option(lines, wan, "device")
        info["proto_before"] = proto
        if proto not in (None, "", "modemmanager"):
            blockers.append("foreign-wan-proto")
        if device not in (None, "", "unisoc-sipc"):
            blockers.append("foreign-wan-device")
        if wan6 is not None:
            allowed = {
                "proto", "device", "ifname", "reqaddress", "reqprefix",
                "auto", "metric", "peerdns", "defaultroute", "disabled",
            }
            wan6_keys = {row_key for _, row_key, _, _ in _rows(lines, wan6)}
            wan6_proto = _get_option(lines, wan6, "proto")
            if (wan6_keys - allowed or wan6_proto not in ("dhcpv6", "none")):
                blockers.append("custom-network-wan6")
            else:
                info["wan6_removed"] = True
    if blockers:
        return original, info, blockers

    if wan is None:
        _append_block(lines, "\n".join((
            "config interface 'wan'",
            " option proto 'modemmanager'",
            " option device 'unisoc-sipc'",
            " option apn_auto '1'",
            " option iptype 'ipv4v6'",
            " option metric '10'",
            " option signalrate '30'",
            " option disable_modem '0'",
            " option init_epsbearer 'keep'",
            " option sourcefilter '0'",
        )), nl)
        info.update(proto_after="modemmanager", apn_policy="auto",
                    iptype="ipv4v6")
    else:
        wan = _named_sections(lines, "interface", "wan")[0]
        explicit_apn = (_get_option(lines, wan, "apn") or "") != ""
        old_auto = _get_option(lines, wan, "apn_auto")
        for key, value in (
            ("proto", "modemmanager"),
            ("device", "unisoc-sipc"),
            ("iptype", "ipv4v6"),
            ("metric", "10"),
            ("signalrate", "30"),
            ("disable_modem", "0"),
            ("init_epsbearer", "keep"),
            ("sourcefilter", "0"),
        ):
            _set_option(lines, "interface", "wan", key, value, nl)
        _delete_key(lines, "interface", "wan", "pdptype")
        if explicit_apn:
            _set_option(lines, "interface", "wan", "apn_auto", "0", nl)
            apn_policy = "explicit"
        elif old_auto == "0":
            _set_option(lines, "interface", "wan", "apn_auto", "0", nl)
            apn_policy = "pinned-default"
        else:
            _delete_key(lines, "interface", "wan", "apn")
            _set_option(lines, "interface", "wan", "apn_auto", "1", nl)
            apn_policy = "auto"
        info.update(proto_after="modemmanager", apn_policy=apn_policy,
                    iptype="ipv4v6")

    _set_option(lines, "interface", "lan", "ip6assign", "64", nl)
    info["lan_ip6assign"] = "64"
    remaining_wan6 = _named_sections(lines, "interface", "wan6")
    if remaining_wan6:
        _delete_section(lines, remaining_wan6[0])
    return "".join(lines), info, blockers


def patch_dhcp(text: str) -> tuple[str, dict, list[str]]:
    lines = text.splitlines(keepends=True)
    nl = _newline(text)
    blockers: list[str] = []
    lan = _one_named(lines, "dhcp", "lan", blockers)
    if lan is None and not blockers:
        blockers.append("missing-dhcp-lan")
    if blockers:
        return text, {}, blockers
    for key, value in (
        ("ra", "server"),
        ("dhcpv6", "server"),
        ("ndp", "disabled"),
    ):
        _set_option(lines, "dhcp", "lan", key, value, nl)
    _set_list(lines, "dhcp", "lan", "ra_flags", ["other-config"], nl)
    for section in reversed(_named_sections(lines, "dhcp", "wan6")):
        _delete_section(lines, section)
    return "".join(lines), {
        "lan_ra": "server",
        "lan_dhcpv6": "server",
        "lan_ndp": "disabled",
        "lan_ra_flags": ["other-config"],
    }, blockers


def patch_firewall(text: str) -> tuple[str, dict, list[str]]:
    lines = text.splitlines(keepends=True)
    nl = _newline(text)
    blockers: list[str] = []
    zones = [item for item in _sections(lines) if item.kind == "zone"
             and _get_option(lines, item, "name") == "wan"]
    if len(zones) != 1:
        blockers.append("missing-or-duplicate-firewall-wan-zone")
        return text, {}, blockers
    old = _get_values(lines, zones[0], "network")
    extra = [item for item in old if item not in ("wan", "wan6", "wan_6")]
    networks = ["wan", "wan_6"] + extra
    _set_list_in_section(lines, zones[0], "network", networks, nl)
    return "".join(lines), {
        "wan_zone_networks": networks,
        "wan6_removed": "wan6" in old,
    }, blockers


def _source_bytes(relative: str) -> bytes:
    source = OVERLAY / relative
    if not source.is_file():
        raise AlignError("missing upstream source: " + relative)
    return source.read_bytes().replace(b"\r\n", b"\n")


def _asset_bytes(target: str) -> bytes:
    if target.startswith("usr/libexec/unisoc-modem/"):
        source = PLUGIN / target
        if not source.is_file():
            raise AlignError("missing upstream APN source: " + target)
        return source.read_bytes().replace(b"\r\n", b"\n")
    source_relative = next(item[1] for item in ASSETS if item[0] == target)
    return _source_bytes(source_relative)


def _validate_root(value: str | Path) -> Path:
    root = Path(value).resolve(strict=True)
    if root.parent == root:
        raise AlignError("refusing filesystem root as offline target")
    if not root.is_dir():
        raise AlignError("offline target is not a directory")
    profile = root / "etc/e5/device-profile"
    if profile.is_symlink() or not profile.is_file():
        raise AlignError("offline target has no regular NX302J profile")
    if profile.read_text(encoding="utf-8").strip() != PROFILE:
        raise AlignError("offline target is not an nx302j profile root")
    return root


def _safe_relative(relative: str) -> PurePosixPath:
    path = PurePosixPath(relative)
    if (path.is_absolute() or not path.parts
            or any(part in ("", ".", "..") for part in path.parts)
            or "\\" in relative):
        raise AlignError("unsafe relative path: " + repr(relative))
    return path


def _parent_symlink(root: Path, relative: str) -> str | None:
    parts = _safe_relative(relative).parts
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            return current.relative_to(root).as_posix()
        if current.exists() and not current.is_dir():
            return current.relative_to(root).as_posix()
    return None


def _runtime_blockers(root: Path) -> list[str]:
    blockers: list[str] = []
    rc_dir = root / "etc/rc.d"
    if rc_dir.is_dir() and not rc_dir.is_symlink():
        for entry in sorted(rc_dir.iterdir(), key=lambda item: item.name):
            match = _RC_LINK.match(entry.name)
            if (match and entry.name.startswith("S")
                    and _legacy_owner_service(match.group(1))):
                blockers.append("legacy-owner-enabled: etc/rc.d/" + entry.name)
    run = root / "run"
    if run.is_dir() and not run.is_symlink():
        for path in sorted(run.iterdir(), key=lambda item: item.name):
            if _legacy_owner_runtime(path.name):
                blockers.append("legacy-owner-runtime: run/" + path.name)
    return blockers


def _usb0_ownership_blockers(root: Path) -> list[str]:
    """Reject netifd ownership of usb0 unless the upstream hotplug owns it."""
    network_path = root / "etc/config/network"
    if network_path.is_symlink() or not network_path.is_file():
        return []
    try:
        text = network_path.read_bytes().replace(
            b"\r\n", b"\n").decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    lines = text.splitlines(keepends=True)
    netifd_ports = False
    for section in _sections(lines):
        if section.kind != "device":
            continue
        if (_get_option(lines, section, "name") != "br-lan"
                and section.name != "br-lan"):
            continue
        if "usb0" in _get_values(lines, section, "ports"):
            netifd_ports = True
            break
    if not netifd_ports:
        return []
    hotplug = root / "etc/hotplug.d/iface/10-e5-usb0"
    if hotplug.is_file() and not hotplug.is_symlink():
        return []
    return ["dangerous-usb0-ownership: netifd-port-without-hotplug"]


def _modemmanager_blockers(root: Path) -> list[str]:
    blockers: list[str] = []
    required = (
        "usr/sbin/ModemManager",
        "usr/bin/mmcli",
        "lib/netifd/proto/modemmanager.sh",
        "etc/init.d/dbus",
        "etc/init.d/modemmanager",
    )
    for relative in required:
        path = root / relative
        if not path.is_file() or path.stat().st_size == 0:
            blockers.append("missing-modemmanager-asset: " + relative)
    if not ((root / "usr/bin/dbus-daemon").is_file()
            or (root / "usr/sbin/dbus-daemon").is_file()):
        blockers.append("missing-modemmanager-asset: dbus-daemon")
    proto = root / "lib/netifd/proto/modemmanager.sh"
    if proto.is_file():
        text = proto.read_bytes().replace(b"\r\n", b"\n").decode(
            "utf-8", "replace")
        for marker in REQUIRED_PROTO_MARKERS:
            if marker not in text:
                blockers.append("missing-modemmanager-hook: " + marker)
    plugin_paths = (
        "usr/lib/ModemManager/libmm-plugin-unisoc.so",
        "lib/ModemManager/libmm-plugin-unisoc.so",
        "usr/lib/aarch64-linux-gnu/ModemManager/libmm-plugin-unisoc.so",
    )
    if not any((root / relative).is_file() for relative in plugin_paths):
        binary = root / "usr/sbin/ModemManager"
        if not binary.is_file() or b"unisoc-sipc" not in binary.read_bytes():
            blockers.append("missing-unisoc-modemmanager-plugin")
    rule_paths = (
        "lib/udev/rules.d/77-mm-unisoc-sipc.rules",
        "usr/lib/udev/rules.d/77-mm-unisoc-sipc.rules",
        "etc/udev/rules.d/77-mm-unisoc-sipc.rules",
    )
    rule_ok = False
    for relative in rule_paths:
        path = root / relative
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            if "ID_MM_UNISOC_SIPC" in text and "sipa_eth0" in text:
                rule_ok = True
                break
    if not rule_ok:
        blockers.append("missing-unisoc-modemmanager-rule")
    return blockers


def _check_regular_target(root: Path, relative: str,
                          blockers: list[str]) -> bool:
    bad_parent = _parent_symlink(root, relative)
    if bad_parent is not None:
        blockers.append("unsafe-destination-parent: " + bad_parent)
        return False
    path = root / relative
    if path.is_symlink() or (path.exists() and not path.is_file()):
        blockers.append("unsafe-destination: " + relative)
        return False
    return True


def _load_config(root: Path, relative: str,
                 blockers: list[str]) -> str | None:
    if not _check_regular_target(root, relative, blockers):
        return None
    path = root / relative
    if not path.is_file():
        blockers.append("missing-config: " + relative)
        return None
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        blockers.append("invalid-config-utf8: " + relative)
        return None


def build_plan(root_value: str | Path):
    """Return the public report and internal actions without writing."""
    root = _validate_root(root_value)
    blockers: list[str] = []
    blockers.extend(_modemmanager_blockers(root))
    blockers.extend(_runtime_blockers(root))
    blockers.extend(_usb0_ownership_blockers(root))
    actions: list[Action] = []
    details: dict = {"network": {}, "dhcp": {}, "firewall": {}}

    transforms = (
        ("network", "etc/config/network", patch_network),
        ("dhcp", "etc/config/dhcp", patch_dhcp),
        ("firewall", "etc/config/firewall", patch_firewall),
    )
    for name, relative, function in transforms:
        original = _load_config(root, relative, blockers)
        if original is None:
            continue
        updated, info, issues = function(original)
        details[name] = info
        blockers.extend("%s: %s" % (name, item) for item in issues)
        if not issues and updated != original:
            actions.append(Action(
                relative, "write", "align-" + name,
                data=updated.encode("utf-8"), mode=0o644))

    for relative, source_relative, mode in ASSETS:
        desired = _asset_bytes(source_relative)
        if not _check_regular_target(root, relative, blockers):
            continue
        path = root / relative
        if not path.is_file() or path.read_bytes() != desired:
            actions.append(Action(
                relative, "write", "stage-upstream-asset",
                data=desired, mode=mode))

    for relative, target in SERVICE_LINKS:
        bad_parent = _parent_symlink(root, relative)
        if bad_parent is not None:
            blockers.append("unsafe-destination-parent: " + bad_parent)
            continue
        path = root / relative
        if path.is_symlink():
            current = os.readlink(path).replace("\\", "/")
            if current != target:
                blockers.append("foreign-service-link: " + relative)
        elif path.exists():
            blockers.append("occupied-service-link: " + relative)
        else:
            actions.append(Action(
                relative, "symlink", "enable-upstream-service", link=target))

    report = {
        "schema": 1,
        "profile": PROFILE,
        "root": str(root),
        "status": "blocked" if blockers else "ready",
        "blockers": sorted(set(blockers)),
        "changes": [
            {"path": item.path, "kind": item.kind, "reason": item.reason}
            for item in actions
        ],
        "details": details,
        "transaction": None,
    }
    return report, actions, root


def _ensure_parent(root: Path, relative: str) -> Path:
    parts = _safe_relative(relative).parts
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise AlignError("symlink in destination parent: "
                             + current.relative_to(root).as_posix())
        if current.exists():
            if not current.is_dir():
                raise AlignError("non-directory destination parent: "
                                 + current.relative_to(root).as_posix())
        else:
            current.mkdir()
    return root / _safe_relative(relative)


def _atomic_write(path: Path, data: bytes, mode: int) -> None:
    descriptor, name = tempfile.mkstemp(prefix=".nx-ipv6-align-",
                                        dir=str(path.parent))
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        _replace_file(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_manifest(path: Path, manifest: dict) -> None:
    data = (json.dumps(manifest, ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n").encode("utf-8")
    _atomic_write(path, data, 0o600)


def _transaction_name(value: str | None) -> str:
    if value is None:
        return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + (
            "-%d" % os.getpid())
    if not _TRANSACTION.fullmatch(value):
        raise AlignError("invalid transaction id")
    return value


def apply_candidate(root_value: str | Path,
                    transaction: str | None = None) -> dict:
    report, actions, root = build_plan(root_value)
    if report["blockers"]:
        return report
    if not actions:
        report["status"] = "unchanged"
        return report
    name = _transaction_name(transaction)
    relative_txn = BACKUP_ROOT + "/" + name
    if _parent_symlink(root, relative_txn + "/manifest.json") is not None:
        raise AlignError("unsafe transaction destination")
    transaction_dir = root / relative_txn
    if os.path.lexists(transaction_dir):
        raise AlignError("transaction already exists: " + name)
    transaction_dir.mkdir(parents=True, mode=0o700)
    backup_dir = transaction_dir / "backups"
    backup_dir.mkdir(mode=0o700)

    records = []
    for index, action in enumerate(actions):
        destination = root / _safe_relative(action.path)
        record = {
            "path": action.path,
            "kind": action.kind,
            "reason": action.reason,
            "existed": False,
            "original_kind": "absent",
            "new_sha256": _sha256(action.data) if action.data is not None else None,
            "new_link": action.link,
        }
        if action.kind == "write":
            if destination.is_file():
                original = destination.read_bytes()
                backup_name = "%04d.bin" % index
                (backup_dir / backup_name).write_bytes(original)
                record.update(
                    existed=True,
                    original_kind="file",
                    original_mode=stat.S_IMODE(destination.stat().st_mode),
                    original_sha256=_sha256(original),
                    backup=backup_name,
                )
            elif os.path.lexists(destination):
                raise AlignError("destination changed during planning: "
                                 + action.path)
        elif action.kind == "symlink":
            if os.path.lexists(destination):
                raise AlignError("link destination changed during planning: "
                                 + action.path)
        else:
            raise AlignError("unsupported action: " + action.kind)
        records.append(record)

    manifest = {
        "schema": 1,
        "profile": PROFILE,
        "transaction": name,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "state": "prepared",
        "actions": records,
    }
    manifest_path = transaction_dir / "manifest.json"
    _write_manifest(manifest_path, manifest)

    try:
        for action in actions:
            destination = _ensure_parent(root, action.path)
            if action.kind == "write":
                if action.data is None or action.mode is None:
                    raise AlignError("incomplete write action")
                if destination.is_symlink():
                    raise AlignError("destination became a symlink: "
                                     + action.path)
                _atomic_write(destination, action.data, action.mode)
            elif action.kind == "symlink":
                if action.link is None:
                    raise AlignError("incomplete symlink action")
                destination.symlink_to(action.link)
    except Exception:
        manifest["state"] = "apply-failed"
        _write_manifest(manifest_path, manifest)
        try:
            restore_manifest(root, manifest, verify_new=False)
        finally:
            raise

    manifest["state"] = "applied"
    manifest["applied"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _write_manifest(manifest_path, manifest)
    report["status"] = "applied"
    report["transaction"] = name
    report["applied_actions"] = len(actions)
    return report


def _load_manifest(root: Path, name: str) -> dict:
    if not _TRANSACTION.fullmatch(name):
        raise AlignError("invalid transaction id")
    relative = BACKUP_ROOT + "/" + name + "/manifest.json"
    bad_parent = _parent_symlink(root, relative)
    if bad_parent is not None:
        raise AlignError("unsafe transaction path")
    path = root / relative
    if path.is_symlink() or not path.is_file():
        raise AlignError("unknown transaction: " + name)
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AlignError("invalid transaction manifest: " + str(error)) from error
    if manifest.get("schema") != 1 or manifest.get("transaction") != name:
        raise AlignError("transaction manifest identity mismatch")
    if manifest.get("profile") != PROFILE:
        raise AlignError("transaction profile mismatch")
    return manifest


def restore_manifest(root: Path, manifest: dict,
                     verify_new: bool = True) -> list[str]:
    """Validate and restore manifest actions; return rollback blockers."""
    blockers: list[str] = []
    transaction_dir = root / BACKUP_ROOT / manifest["transaction"]
    for record in manifest["actions"]:
        relative = record["path"]
        bad_parent = _parent_symlink(root, relative)
        if bad_parent is not None:
            blockers.append("unsafe-rollback-parent: " + bad_parent)
            continue
        destination = root / relative
        if verify_new:
            if record["kind"] == "write":
                if destination.is_symlink() or not destination.is_file():
                    blockers.append(ROLLBACK_MISMATCH + ": " + relative)
                elif _sha256(destination.read_bytes()) != record["new_sha256"]:
                    blockers.append(ROLLBACK_MISMATCH + ": " + relative)
            elif record["kind"] == "symlink":
                if not destination.is_symlink():
                    blockers.append(ROLLBACK_MISMATCH + ": " + relative)
                elif (os.readlink(destination).replace("\\", "/")
                      != record["new_link"]):
                    blockers.append(ROLLBACK_MISMATCH + ": " + relative)
        if record.get("original_kind") == "file":
            backup_name = record.get("backup")
            if not isinstance(backup_name, str) or "/" in backup_name:
                blockers.append("invalid-backup-reference: " + relative)
                continue
            backup = transaction_dir / "backups" / backup_name
            if (backup.is_symlink() or not backup.is_file()
                    or _sha256(backup.read_bytes())
                    != record.get("original_sha256")):
                blockers.append("backup-integrity-failed: " + relative)
    if blockers:
        return blockers

    for record in reversed(manifest["actions"]):
        destination = root / record["path"]
        if record.get("original_kind") == "file":
            backup = transaction_dir / "backups" / record["backup"]
            _atomic_write(destination, backup.read_bytes(),
                          int(record["original_mode"]))
        elif record.get("original_kind") == "absent":
            if destination.is_symlink() or destination.is_file():
                destination.unlink()
        else:
            raise AlignError("unsupported original kind for "
                             + record["path"])
    return []


def rollback_candidate(root_value: str | Path, transaction: str) -> dict:
    root = _validate_root(root_value)
    manifest = _load_manifest(root, transaction)
    report = {
        "schema": 1,
        "profile": PROFILE,
        "root": str(root),
        "status": "blocked",
        "blockers": [],
        "transaction": transaction,
    }
    blockers = restore_manifest(root, manifest, verify_new=True)
    if blockers:
        report["blockers"] = sorted(set(blockers))
        return report
    manifest["state"] = "rolled-back"
    manifest["rolled_back"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime())
    manifest_path = root / BACKUP_ROOT / transaction / "manifest.json"
    _write_manifest(manifest_path, manifest)
    report["status"] = "rolled-back"
    return report


def transaction_status(root_value: str | Path) -> dict:
    root = _validate_root(root_value)
    base = root / BACKUP_ROOT
    rows = []
    if base.is_dir() and not base.is_symlink():
        for path in sorted(base.iterdir(), key=lambda item: item.name):
            manifest = path / "manifest.json"
            if manifest.is_file() and not manifest.is_symlink():
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    rows.append({
                        "transaction": data.get("transaction"),
                        "state": data.get("state"),
                        "actions": len(data.get("actions", [])),
                    })
                except (OSError, ValueError):
                    rows.append({"transaction": path.name,
                                 "state": "invalid", "actions": 0})
    return {"schema": 1, "profile": PROFILE, "root": str(root),
            "transactions": rows}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="plan",
                        choices=("plan", "apply", "rollback", "status"))
    parser.add_argument("--root", required=True, type=Path,
                        help="offline nx302j OpenWrt root directory")
    parser.add_argument("--transaction",
                        help="transaction id for apply or rollback")
    parser.add_argument("--json", action="store_true")
    return parser


def _print_report(report: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print("status: " + report["status"])
    print("root: " + report["root"])
    for change in report.get("changes", []):
        print("planned %s: %s (%s)" % (
            change["kind"], change["path"], change["reason"]))
    for blocker in report.get("blockers", []):
        print("blocked: " + blocker)
    if report.get("transaction"):
        print("transaction: " + report["transaction"])


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "plan":
            report, _, _ = build_plan(args.root)
            _print_report(report, args.json)
            return 0 if report["status"] == "ready" else 1
        if args.command == "apply":
            report = apply_candidate(args.root, args.transaction)
            _print_report(report, args.json)
            return 0 if report["status"] in ("applied", "unchanged") else 1
        if args.command == "rollback":
            if not args.transaction:
                raise AlignError("--transaction is required for rollback")
            report = rollback_candidate(args.root, args.transaction)
            _print_report(report, args.json)
            return 0 if report["status"] == "rolled-back" else 1
        report = transaction_status(args.root)
        print(json.dumps(report, ensure_ascii=False, indent=2)
              if args.json else report)
        return 0
    except (AlignError, OSError, ValueError) as error:
        payload = {"status": "error", "root": str(args.root),
                   "blockers": [str(error)]}
        print(json.dumps(payload, ensure_ascii=False, indent=2)
              if args.json else "error: " + str(error),
              file=sys.stdout if args.json else sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
