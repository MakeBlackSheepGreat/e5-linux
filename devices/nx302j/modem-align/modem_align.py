#!/usr/bin/env python3
"""Build and verify the offline NX302J ModemManager/Unisoc alignment candidate.

This tool reads local workspace artifacts and an explicit read-only snapshot.
It never contacts a device, invokes service scripts, opens AT ports, loads
modules, changes UCI, or writes to a live root.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import stat
import struct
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
E5_ROOT = HERE.parents[2]
PROJECT = HERE.parents[3]
MODEM_TAR = (
    PROJECT
    / "artifacts/nx-display/native/lts2/modem-r951/modemmanager-extracted.tar"
)
MODEM_APK = (
    PROJECT
    / "artifacts/nx-display/native/lts2/modem-r951/modemmanager-1.24.0-r951.apk"
)
KERNEL_CANDIDATE = (
    PROJECT / "artifacts/nx-display/native/lts2/candidate11"
)
EVIDENCE = HERE / "evidence/nx302j-readonly-20261218.json"
DEFAULT_CANDIDATE = HERE / "candidate"
ASSETS = HERE / "assets"

SCHEMA_SOURCE = "nx302j-modem-align-source/v1"
SCHEMA_MANIFEST = "nx302j-modem-align-manifest/v1"
SCHEMA_VERIFY = "nx302j-modem-align-verify/v1"
SCHEMA_ACTIVATION = "nx302j-modem-align-activation/v1"

PROFILE = "nx302j"
RELEASE = "6.18.54-nx302j-lts3"

TAR_CORE_EXACT = frozenset(
    {
        "usr/sbin/ModemManager",
        "usr/sbin/ModemManager-wrapper",
        "usr/sbin/ModemManager-monitor",
        "usr/sbin/modemmanager-unisoc-renew",
        "usr/bin/mmcli",
        "usr/lib/libmm-glib.so.0",
        "usr/lib/libmm-glib.so.0.11.0",
        "usr/lib/ModemManager/connection.d/10-report-down",
        "usr/share/ModemManager/modemmanager.common",
        "lib/netifd/proto/modemmanager.sh",
        "etc/init.d/modemmanager",
        "etc/hotplug.d/wwan/25-modemmanager-wwan",
        "etc/hotplug.d/wwan/26-e5-sipa-eth",
        "etc/hotplug.d/tty/25-modemmanager-tty",
        "etc/hotplug.d/net/25-modemmanager-net",
        "usr/libexec/e5-mm-report-ports",
        "etc/dbus-1/system.d/org.freedesktop.ModemManager1.conf",
        "usr/share/dbus-1/system-services/org.freedesktop.ModemManager1.service",
    }
)

UPSTREAM_PHASE_A = {
    "lib/udev/rules.d/78-mm-e5-sipc.rules": (
        "openwrt/overlay/lib/udev/rules.d/78-mm-e5-sipc.rules",
        0o644,
    ),
}

UPSTREAM_PHASE_B = {
    "etc/init.d/e5-sipc-wwan": (
        "openwrt/overlay/etc/init.d/e5-sipc-wwan",
        0o755,
    ),
    "usr/libexec/unisoc-modem/apn": (
        "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/apn",
        0o755,
    ),
    "usr/libexec/unisoc-modem/apn-worker": (
        "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/apn-worker",
        0o755,
    ),
    "usr/libexec/unisoc-modem/apn.uc": (
        "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/apn.uc",
        0o644,
    ),
    "usr/libexec/unisoc-modem/roaming": (
        "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/roaming",
        0o755,
    ),
    "usr/libexec/unisoc-modem/radio-allowed": (
        "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/radio-allowed",
        0o755,
    ),
    "usr/libexec/unisoc-modem/t551m-at": (
        "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/t551m-at",
        0o755,
    ),
    "etc/init.d/t551m-at": (
        "devices/t551m/at-service",
        0o755,
    ),
}

GENERATED_PHASE_B: dict[str, tuple[str, int]] = {}

PROJECTIONS = {
    "projections/activation-network.batch": "assets/activation-network.batch",
    "projections/activation-unisoc-modem.batch": (
        "assets/activation-unisoc-modem.batch"
    ),
}

DEFERRED = (
    {
        "path": "usr/libexec/rpcd/modemmanager",
        "reason": "requires lua-cjson, absent from the current NX302J root",
    },
    {
        "path": "usr/libexec/e5-network-recovery",
        "reason": (
            "requires dbus-monitor from dbus-utils and upstream Python roaming "
            "policy output; current NX helper returns roaming_invalid"
        ),
    },
    {
        "path": "etc/init.d/e5-network-recovery",
        "reason": "depends on deferred e5-network-recovery and e5-background",
    },
    {
        "path": "etc/init.d/e5-mm-state",
        "reason": (
            "requires /usr/libexec/e5-background and the bundled dbus_next wheel, "
            "both absent from the current NX302J root"
        ),
    },
    {
        "path": "etc/init.d/e5-modemd",
        "reason": "requires a matching compiled /usr/sbin/e5-modemd binary",
    },
)

REQUIRED_RUNTIME_PACKAGES = ("dbus", "glib2", "libc", "ppp", "python3")
CORE_ELF_FILES = ("usr/sbin/ModemManager", "usr/bin/mmcli", "usr/lib/libmm-glib.so.0.11.0")
CORE_ELF_NEEDED = {
    "usr/sbin/ModemManager": {
        "libmm-glib.so.0",
        "libglib-2.0.so.0",
        "libgio-2.0.so.0",
        "libgobject-2.0.so.0",
        "libgcc_s.so.1",
        "libc.so",
    },
    "usr/bin/mmcli": {
        "libmm-glib.so.0",
        "libglib-2.0.so.0",
        "libgio-2.0.so.0",
        "libgobject-2.0.so.0",
        "libgcc_s.so.1",
        "libc.so",
    },
    "usr/lib/libmm-glib.so.0.11.0": {
        "libglib-2.0.so.0",
        "libgio-2.0.so.0",
        "libgobject-2.0.so.0",
        "libgcc_s.so.1",
        "libc.so",
    },
}

REQUIRED_KERNEL_CONFIG = {
    "CONFIG_WWAN": {"y"},
    "CONFIG_UNISOC_SIPC": {"y", "m"},
    "CONFIG_UNISOC_SIPC_WWAN": {"y", "m"},
    "CONFIG_UNISOC_SIPC_SPIPE": {"y", "m"},
    "CONFIG_UNISOC_SIPA_V3": {"y", "m"},
    "CONFIG_UNISOC_SIPA_ETH": {"y", "m"},
}
REQUIRED_MODULE_FILES = (
    "sipc-core.ko",
    "sipc_wwan.ko",
    "spipe.ko",
    "sipa-core.ko",
    "sipa_eth.ko",
    "sprd_power_manager.ko",
    "unisoc-mailbox.ko",
)

UNISOC_MARKERS = (
    b"unisoc-sipc",
    b"mm-broadband-modem-unisoc",
)
RULE_MARKERS = (b"ID_MM_UNISOC_SIPC", b"sprd-spipe", b"sipa_eth0")
FORBIDDEN_ARCHIVE_MARKERS = (
    "/etc/rc.d/",
    "/etc/config/network",
    "/usr/libexec/unisoc-modem/nx-mm-at",
    "/usr/libexec/e5-network-recovery",
    "/usr/libexec/rpcd/modemmanager",
    "/usr/libexec/e5-mm-state",
    "/usr/sbin/e5-modemd",
    "/etc/init.d/e5-modemd",
)


class ModemAlignError(RuntimeError):
    """An unsafe or inconsistent offline input was rejected."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".modem-align-", dir=str(path.parent)
    )
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(temp_path, mode)
        _replace_file(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _relative_posix(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _normalise_member(name: str) -> str:
    value = name
    if value.startswith("./"):
        value = value[2:]
    if (
        not value
        or value.startswith("/")
        or "\\" in value
        or "\x00" in value
    ):
        raise ModemAlignError("unsafe archive member path: " + repr(name))
    pure = PurePosixPath(value)
    if any(part in ("", ".", "..") for part in pure.parts):
        raise ModemAlignError("unsafe archive member path: " + repr(name))
    return pure.as_posix()


def _safe_rel(relative: str) -> str:
    return _normalise_member(relative)


def _normalised_text(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink():
        raise ModemAlignError("missing regular source file: " + str(path))
    return path.read_bytes().replace(b"\r\n", b"\n")


def parse_elf(data: bytes, label: str) -> dict[str, object]:
    if len(data) < 64 or data[:4] != b"\x7fELF":
        raise ModemAlignError(label + " is not an ELF file")
    if data[4] != 2 or data[5] != 1:
        raise ModemAlignError(label + " is not little-endian ELF64")
    e_type, e_machine = struct.unpack_from("<HH", data, 16)
    e_phoff = struct.unpack_from("<Q", data, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    segments = []
    for index in range(e_phnum):
        offset = e_phoff + index * e_phentsize
        if offset + 56 > len(data):
            raise ModemAlignError(label + " has a truncated program header")
        segments.append(struct.unpack_from("<IIQQQQQQ", data, offset))
    interpreter = None
    dynamic = None
    for (
        p_type,
        _flags,
        p_offset,
        _vaddr,
        _paddr,
        p_filesz,
        _memsz,
        _align,
    ) in segments:
        if p_offset + p_filesz > len(data):
            raise ModemAlignError(label + " has a segment outside the file")
        if p_type == 3 and p_filesz < 4096:
            interpreter = (
                data[p_offset : p_offset + p_filesz]
                .split(b"\0", 1)[0]
                .decode("ascii", "replace")
            )
        elif p_type == 2:
            dynamic = data[p_offset : p_offset + p_filesz]
    entries = []
    if dynamic is not None:
        for offset in range(0, len(dynamic) - 15, 16):
            tag, value = struct.unpack_from("<qQ", dynamic, offset)
            if tag == 0:
                break
            entries.append((tag, value))
    strtab_address = next((value for tag, value in entries if tag == 5), None)
    strtab = None
    if strtab_address is not None:
        for (
            p_type,
            _flags,
            p_offset,
            p_vaddr,
            _paddr,
            p_filesz,
            _memsz,
            _align,
        ) in segments:
            if p_type == 1 and p_vaddr <= strtab_address < p_vaddr + p_filesz:
                start = p_offset + (strtab_address - p_vaddr)
                strtab = data[start : p_offset + p_filesz]
                break
    if strtab is None:
        raise ModemAlignError(label + " has no resolvable dynamic string table")

    def read_string(offset: int) -> str:
        end = strtab.find(b"\0", offset)
        if end < 0:
            raise ModemAlignError(label + " has an unterminated dynamic string")
        return strtab[offset:end].decode("ascii", "strict")

    needed = []
    soname = None
    for tag, value in entries:
        if tag == 1:
            needed.append(read_string(value))
        elif tag == 14:
            soname = read_string(value)
    return {
        "type": e_type,
        "machine": e_machine,
        "interpreter": interpreter,
        "needed": needed,
        "soname": soname,
    }


def _open_source_archive(path: Path = MODEM_TAR):
    if not path.is_file():
        raise ModemAlignError("ModemManager archive is missing: " + str(path))
    try:
        archive = tarfile.open(path, "r:*")
    except (OSError, tarfile.TarError) as exc:
        raise ModemAlignError("cannot open ModemManager archive: " + str(exc)) from exc
    return archive


def inspect_source_archive(path: Path = MODEM_TAR) -> dict[str, object]:
    entries: dict[str, tuple[tarfile.TarInfo, bytes | None]] = {}
    with _open_source_archive(path) as archive:
        for member in archive:
            if member.isdir():
                continue
            relative = _normalise_member(member.name)
            if relative in entries:
                raise ModemAlignError("duplicate archive member: " + relative)
            if member.issym():
                target = member.linkname
                resolved = posixpath.normpath(
                    posixpath.join(posixpath.dirname(relative), target)
                )
                if (
                    not target
                    or target.startswith("/")
                    or "\\" in target
                    or resolved == ".."
                    or resolved.startswith("../")
                    or resolved.startswith("/")
                ):
                    raise ModemAlignError("unsafe archive symlink: " + relative)
                entries[relative] = (member, None)
            elif member.isfile():
                handle = archive.extractfile(member)
                if handle is None:
                    raise ModemAlignError("unreadable archive member: " + relative)
                entries[relative] = (member, handle.read())
            else:
                raise ModemAlignError("unsupported archive member: " + relative)
    for required in TAR_CORE_EXACT:
        if required not in entries:
            raise ModemAlignError("archive is missing " + required)
    mm_bytes = entries["usr/sbin/ModemManager"][1] or b""
    matched_markers = [item.decode("ascii") for item in UNISOC_MARKERS if item in mm_bytes]
    if len(matched_markers) != len(UNISOC_MARKERS):
        raise ModemAlignError("ModemManager archive lacks built-in Unisoc markers")
    rule = entries["lib/udev/rules.d/77-mm-unisoc-sipc.rules"][1] or b""
    if not all(marker in rule for marker in RULE_MARKERS):
        raise ModemAlignError("77-mm-unisoc-sipc.rules lacks required Unisoc tags")
    netifd = entries["lib/netifd/proto/modemmanager.sh"][1] or b""
    netifd_markers = (
        b"modemmanager-unisoc-renew",
        b"proto_modemmanager_init_config",
        b"unisoc-apn-selection",
        b"unisoc-data-rf-independent",
    )
    if not all(marker in netifd for marker in netifd_markers):
        raise ModemAlignError("patched netifd ModemManager protocol is incomplete")
    elf = {}
    for name in CORE_ELF_FILES:
        data = entries[name][1]
        if data is None:
            raise ModemAlignError("ELF member is not regular: " + name)
        info = parse_elf(data, name)
        if info["machine"] != 183:
            raise ModemAlignError(name + " is not AArch64")
        if set(info["needed"]) != CORE_ELF_NEEDED[name]:
            raise ModemAlignError(name + " has unexpected ELF dependencies")
        if name in ("usr/sbin/ModemManager", "usr/bin/mmcli"):
            if info["interpreter"] != "/lib/ld-musl-aarch64.so.1":
                raise ModemAlignError(name + " has an unexpected interpreter")
        elf[name] = info
    return {
        "schema": SCHEMA_SOURCE,
        "archive": _relative_posix(path),
        "archive_sha256": sha256_file(path),
        "apk": _relative_posix(MODEM_APK) if MODEM_APK.is_file() else None,
        "apk_sha256": sha256_file(MODEM_APK) if MODEM_APK.is_file() else None,
        "member_count": len(entries),
        "unisoc_markers": matched_markers,
        "netifd_markers": [item.decode("ascii") for item in netifd_markers],
        "rule_markers": [item.decode("ascii") for item in RULE_MARKERS],
        "elf": elf,
        "entries": entries,
    }


def _tar_member_bytes(entries: dict[str, tuple[tarfile.TarInfo, bytes | None]], name: str):
    member, data = entries[name]
    if member.issym():
        return None, member.linkname, stat.S_IMODE(member.mode) or 0o777
    if data is None:
        raise ModemAlignError("archive member has no data: " + name)
    return data, None, stat.S_IMODE(member.mode)


def _load_snapshot(path: Path = EVIDENCE) -> dict[str, object]:
    if not path.is_file():
        raise ModemAlignError("read-only evidence snapshot is missing: " + str(path))
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ModemAlignError("cannot read evidence snapshot: " + str(exc)) from exc
    if snapshot.get("schema") != "nx302j-modem-align-snapshot/v1":
        raise ModemAlignError("unexpected evidence snapshot schema")
    if snapshot.get("device", {}).get("profile") != PROFILE:
        raise ModemAlignError("evidence snapshot is not an NX302J capture")
    return snapshot


def _inspect_kernel_candidate(path: Path, snapshot: dict[str, object]) -> dict[str, object]:
    if not path.is_dir():
        raise ModemAlignError("kernel candidate is missing: " + str(path))
    try:
        release = (path / "kernel.release").read_text(encoding="utf-8").strip()
        config_text = (path / "config").read_text(encoding="utf-8")
        support = json.loads(
            (path / "container-support.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        raise ModemAlignError("incomplete kernel candidate: " + str(exc)) from exc
    if release != RELEASE:
        raise ModemAlignError("kernel candidate release mismatch")
    config = {}
    for line in config_text.splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            config[key] = value
    for key, accepted in REQUIRED_KERNEL_CONFIG.items():
        if config.get(key) not in accepted:
            raise ModemAlignError("kernel candidate lacks " + key)
    hashes = support.get("sha256", {})
    if support.get("release") != release or not isinstance(hashes, dict):
        raise ModemAlignError("invalid kernel candidate support manifest")
    for name in ("config", "kernel.release", "modules.in-tree", "modules.tar"):
        artifact = path / name
        if not artifact.is_file() or hashes.get(name) != sha256_file(artifact):
            raise ModemAlignError("kernel candidate artifact hash mismatch: " + name)
    module_bytes = {}
    archive_path = path / "modules.tar"
    with tarfile.open(archive_path, "r:*") as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith(".ko"):
                continue
            name = PurePosixPath(member.name).name
            if member.name.startswith("/") or "/../" in member.name:
                raise ModemAlignError("unsafe kernel module archive member")
            if name in REQUIRED_MODULE_FILES:
                handle = archive.extractfile(member)
                if handle is None:
                    raise ModemAlignError("unreadable kernel module: " + name)
                module_bytes[name] = handle.read()
    module_hashes = {}
    snapshot_modules = snapshot.get("modules", {}).get("files", {})
    for name in REQUIRED_MODULE_FILES:
        digest = hashes.get("modules/" + name)
        data = module_bytes.get(name)
        if not isinstance(digest, str) or data is None:
            raise ModemAlignError("kernel candidate is missing " + name)
        if sha256_bytes(data) != digest:
            raise ModemAlignError("kernel candidate module hash mismatch: " + name)
        if snapshot_modules.get(name) != digest:
            raise ModemAlignError("kernel candidate differs from current device: " + name)
        module_hashes[name] = digest
    return {
        "path": _relative_posix(path),
        "release": release,
        "config": {key: config[key] for key in REQUIRED_KERNEL_CONFIG},
        "modules_sha256": module_hashes,
        "matches_snapshot": True,
    }


def _candidate_tar_entries(source: dict[str, object]) -> list[dict[str, object]]:
    entries = source["entries"]
    selected = []
    for name in sorted(entries):
        if (
            name in TAR_CORE_EXACT
            or name.startswith("lib/udev/rules.d/77-mm-")
            or name == "lib/udev/rules.d/80-mm-candidate.rules"
        ):
            data, target, mode = _tar_member_bytes(entries, name)
            selected.append(
                {
                    "archive_path": "phase-a-core/" + name,
                    "live_path": name,
                    "phase": "phase-a-core",
                    "kind": "symlink" if target is not None else "file",
                    "mode": f"{mode:04o}",
                    "data": data,
                    "link_target": target,
                    "source": source["archive"],
                    "reason": "bundled E5 ModemManager 1.24.0-r951 asset",
                }
            )
    return selected


def _upstream_entries(mapping: dict[str, tuple[str, int]], phase: str):
    records = []
    for live_path in sorted(mapping):
        source_rel, mode = mapping[live_path]
        source_path = E5_ROOT / source_rel
        data = _normalised_text(source_path)
        records.append(
            {
                "archive_path": phase + "/" + live_path,
                "live_path": live_path,
                "phase": phase,
                "kind": "file",
                "mode": f"{mode:04o}",
                "data": data,
                "link_target": None,
                "source": "e5-linux/" + source_rel,
                "reason": "shared changxing60/E5 source, staged outside the live root",
            }
        )
    return records


def _generated_entries(mapping: dict[str, tuple[str, int]], phase: str, source_root: Path):
    records = []
    for live_path in sorted(mapping):
        source_rel, mode = mapping[live_path]
        source_path = source_root / source_rel
        data = _normalised_text(source_path)
        records.append(
            {
                "archive_path": phase + "/" + live_path,
                "live_path": live_path,
                "phase": phase,
                "kind": "file",
                "mode": f"{mode:04o}",
                "data": data,
                "link_target": None,
                "source": _relative_posix(source_path),
                "reason": "board-local bridge for future owner cutover",
            }
        )
    return records


def _projection_entries():
    records = []
    for archive_path in sorted(PROJECTIONS):
        source_path = HERE / PROJECTIONS[archive_path]
        data = _normalised_text(source_path)
        records.append(
            {
                "archive_path": archive_path,
                "live_path": None,
                "phase": "projections",
                "kind": "file",
                "mode": "0644",
                "data": data,
                "link_target": None,
                "source": _relative_posix(source_path),
                "reason": "non-live activation projection, not a live configuration file",
            }
        )
    return records


def _manifest_file_record(record: dict[str, object]) -> dict[str, object]:
    result = {
        "archive_path": record["archive_path"],
        "live_path": record["live_path"],
        "phase": record["phase"],
        "kind": record["kind"],
        "mode": record["mode"],
        "source": record["source"],
        "reason": record["reason"],
    }
    if record["kind"] == "symlink":
        result["link_target"] = record["link_target"]
    else:
        result["sha256"] = sha256_bytes(record["data"])
        result["size"] = len(record["data"])
    return result


def _write_candidate_tar(path: Path, records: list[dict[str, object]]) -> None:
    directories: set[str] = {"phase-a-core", "phase-b-cutover", "projections"}
    for record in records:
        parent = PurePosixPath(record["archive_path"]).parent
        while str(parent) not in ("", "."):
            directories.add(parent.as_posix())
            parent = parent.parent
    with tarfile.open(path, "w") as archive:
        for directory in sorted(directories):
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            archive.addfile(info)
        for record in sorted(records, key=lambda item: item["archive_path"]):
            info = tarfile.TarInfo(record["archive_path"])
            info.mode = int(record["mode"], 8)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            if record["kind"] == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = record["link_target"]
                archive.addfile(info)
            else:
                info.type = tarfile.REGTYPE
                info.size = len(record["data"])
                archive.addfile(info, io.BytesIO(record["data"]))


def _activation_report(manifest: dict[str, object], snapshot: dict[str, object]):
    owners = snapshot.get("owners", {})
    network = snapshot.get("network", {})
    packages = snapshot.get("packages", {}).get("installed", {})
    paths = snapshot.get("runtime_paths", {})
    helpers = snapshot.get("helpers", {}).get("nx", {})
    blockers = []
    observations = []
    channels = owners.get("at_channels", [])
    owner_pids = owners.get("at_owner_pids") or owners.get("at_owner_pid")
    if channels or owner_pids:
        blockers.append(
            "legacy-at-owner-active: raw AT owner holds stty_nr"
            + ("," + ",".join(str(item) for item in channels) if channels else "")
        )
    if not owners.get("sipc_wwan_loaded", False):
        observations.append("sipc_wwan module is present but not loaded")
    wan_proto = network.get("proto")
    if wan_proto and wan_proto != "modemmanager":
        blockers.append("legacy-wan-proto: network.wan.proto is not modemmanager")
    if network.get("up") is True and network.get("ipv4"):
        observations.append(
            "current IPv4 remains up on "
            + str(network.get("device"))
            + " "
            + ",".join(network.get("ipv4", []))
        )
    else:
        blockers.append("current-ipv4-not-healthy: refusing cutover planning")
    required_modules = manifest.get("kernel", {}).get("modules_sha256", {})
    snapshot_modules = snapshot.get("modules", {}).get("files", {})
    for name, digest in required_modules.items():
        if snapshot_modules.get(name) != digest:
            blockers.append("kernel-module-mismatch: " + name)
    for package in REQUIRED_RUNTIME_PACKAGES:
        if package not in packages:
            blockers.append("missing-core-package: " + package)
    candidate_helpers = manifest.get("helpers", {}).get("phase_b", {})
    aligned = True
    for name, meta in candidate_helpers.items():
        current = helpers.get(name, {}).get("sha256")
        if current != meta.get("sha256"):
            aligned = False
            blockers.append("helper-cutover-required: " + name)
    if not aligned:
        observations.append(
            "current NX ucode APN/roaming helpers differ from the E5 helper set"
        )
    if "dbus-utils" not in packages:
        blockers.append("deferred-dbus-utils: dbus-monitor absent")
    if "lua-cjson" not in packages:
        blockers.append("deferred-lua-cjson: modemmanager-rpcd absent")
    if paths.get("e5_background") is False:
        blockers.append("deferred-e5-background: e5-mm-state cannot start")
    if paths.get("dbus_next_wheel") is False:
        blockers.append("deferred-dbus-next: e5-mm-state cannot subscribe")
    if paths.get("e5_modemd") is False:
        blockers.append("deferred-e5-modemd: matching static binary absent")
    blockers.extend(
        [
            "reboot-driven-trial-required: live AT owner switch remains forbidden",
            "pre-dial-replay-must-be-disabled-or-redesigned: replay marker is tmpfs",
            "hardware-load-of-sipc_wwan-unverified: owner observation forbids loading",
        ]
    )
    return {
        "schema": SCHEMA_ACTIVATION,
        "status": "offline-candidate-stageable-activation-blocked",
        "candidate_archive": manifest.get("candidate", {}).get("archive"),
        "offline_candidate_stageable": bool(
            network.get("up") is True and network.get("ipv4")
        ),
        "activation_ready": False,
        "live_write_performed": False,
        "live_owner_switch_allowed": False,
        "requires_reboot_based_boot_trial": True,
        "keep_android_b": True,
        "current_network_healthy": bool(
            network.get("up") is True and network.get("ipv4")
        ),
        "current_ipv4": list(network.get("ipv4", [])),
        "current_default_route_device": network.get("default_route_device"),
        "observations": observations,
        "blockers": blockers,
        "deferred": list(DEFERRED),
    }


def build_candidate(
    output: Path = DEFAULT_CANDIDATE,
    snapshot_path: Path = EVIDENCE,
    kernel_candidate: Path = KERNEL_CANDIDATE,
) -> dict[str, object]:
    output = Path(output).resolve()
    if output == PROJECT.resolve() or output == HERE.resolve():
        raise ModemAlignError("refusing an unsafe candidate output directory")
    snapshot = _load_snapshot(snapshot_path)
    source = inspect_source_archive()
    kernel = _inspect_kernel_candidate(Path(kernel_candidate), snapshot)
    records = _candidate_tar_entries(source)
    records.extend(_upstream_entries(UPSTREAM_PHASE_A, "phase-a-core"))
    records.extend(_upstream_entries(UPSTREAM_PHASE_B, "phase-b-cutover"))
    records.extend(_generated_entries(GENERATED_PHASE_B, "phase-b-cutover", HERE))
    records.extend(_projection_entries())
    for record in records:
        if "/etc/rc.d/" in "/" + record["archive_path"]:
            raise ModemAlignError("candidate must not contain rc.d links")
        if "/etc/config/" in "/" + record["archive_path"]:
            raise ModemAlignError("candidate must not contain live UCI config")
    output.mkdir(parents=True, exist_ok=True)
    archive_path = output / "payload.tar"
    manifest_path = output / "manifest.json"
    descriptor, temp_name = tempfile.mkstemp(
        prefix=".payload-", suffix=".tar", dir=str(output)
    )
    os.close(descriptor)
    temp_archive = Path(temp_name)
    try:
        _write_candidate_tar(temp_archive, records)
        _replace_file(temp_archive, archive_path)
    finally:
        if temp_archive.exists():
            temp_archive.unlink()
    file_records = [_manifest_file_record(item) for item in records]
    helper_meta = {}
    for name in ("apn", "roaming", "apn.uc"):
        phase_path = "phase-b-cutover/usr/libexec/unisoc-modem/" + name
        record = next(
            item for item in file_records if item["archive_path"] == phase_path
        )
        helper_meta[name] = {
            "sha256": record["sha256"],
            "source": record["source"],
        }
    manifest = {
        "schema": SCHEMA_MANIFEST,
        "candidate": {
            "name": "nx302j-modemmanager-unisoc",
            "profile": PROFILE,
            "modemmanager_version": "1.24.0-r951",
            "archive": _relative_posix(archive_path),
            "archive_sha256": sha256_file(archive_path),
            "manifest": _relative_posix(manifest_path),
            "hardware_verified": False,
        },
        "source": {
            key: source[key]
            for key in (
                "schema",
                "archive",
                "archive_sha256",
                "apk",
                "apk_sha256",
                "member_count",
                "unisoc_markers",
                "netifd_markers",
                "rule_markers",
                "elf",
            )
        },
        "snapshot": {
            "path": _relative_posix(Path(snapshot_path)),
            "sha256": sha256_file(Path(snapshot_path)),
            "captured_utc": snapshot.get("captured_utc"),
        },
        "kernel": kernel,
        "phases": {
            "phase-a-core": {
                "purpose": (
                    "Inert ModemManager binaries, mmcli, libmm-glib, rules, "
                    "hotplug helpers and D-Bus policy. No rc.d links."
                ),
                "files": sum(
                    1 for item in file_records if item["phase"] == "phase-a-core"
                ),
            },
            "phase-b-cutover": {
                "purpose": (
                    "Install only with the reboot-based owner cutover. Contains "
                    "the sipc_wwan loader, E5 APN/roaming helpers and upstream "
                    "t551m-at on the disjoint nr2/nr6/nr7 channels."
                ),
                "files": sum(
                    1 for item in file_records if item["phase"] == "phase-b-cutover"
                ),
            },
            "projections": {
                "purpose": (
                    "Non-live UCI projections. Never copy directly to /etc/config."
                ),
                "files": sum(
                    1 for item in file_records if item["phase"] == "projections"
                ),
            },
        },
        "required_runtime": {
            "packages": list(REQUIRED_RUNTIME_PACKAGES),
            "elf_needed": {
                name: sorted(dependencies)
                for name, dependencies in CORE_ELF_NEEDED.items()
            },
            "kernel_modules": list(REQUIRED_MODULE_FILES),
            "network_ipv4_only": True,
        },
        "helpers": {
            "phase_b": helper_meta,
        },
        "projections": [
            item["archive_path"]
            for item in file_records
            if item["phase"] == "projections"
        ],
        "files": file_records,
        "deferred": list(DEFERRED),
        "invariants": {
            "rc_links": [],
            "live_network_config_modified": False,
            "live_owner_switched": False,
            "device_written": False,
        },
    }
    report = _activation_report(manifest, snapshot)
    manifest["activation"] = report
    _atomic_write(manifest_path, _json_bytes(manifest))
    return manifest


def verify_candidate(candidate: Path = DEFAULT_CANDIDATE) -> dict[str, object]:
    candidate = Path(candidate).resolve()
    manifest_path = candidate / "manifest.json"
    archive_path = candidate / "payload.tar"
    if not manifest_path.is_file() or not archive_path.is_file():
        raise ModemAlignError("candidate manifest or payload is missing")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ModemAlignError("cannot read candidate manifest: " + str(exc)) from exc
    if manifest.get("schema") != SCHEMA_MANIFEST:
        raise ModemAlignError("unexpected candidate manifest schema")
    expected_archive_hash = manifest.get("candidate", {}).get("archive_sha256")
    if sha256_file(archive_path) != expected_archive_hash:
        raise ModemAlignError("candidate payload hash mismatch")
    expected = {item["archive_path"]: item for item in manifest.get("files", [])}
    seen = set()
    with tarfile.open(archive_path, "r:*") as archive:
        for member in archive:
            if member.isdir():
                continue
            name = _normalise_member(member.name)
            for marker in FORBIDDEN_ARCHIVE_MARKERS:
                if marker in "/" + name:
                    raise ModemAlignError("forbidden candidate member: " + name)
            record = expected.get(name)
            if record is None:
                raise ModemAlignError("unexpected candidate member: " + name)
            if name in seen:
                raise ModemAlignError("duplicate candidate member: " + name)
            seen.add(name)
            mode = stat.S_IMODE(member.mode)
            if f"{mode:04o}" != record["mode"]:
                raise ModemAlignError("candidate mode mismatch: " + name)
            if record["kind"] == "symlink":
                if not member.issym() or member.linkname != record["link_target"]:
                    raise ModemAlignError("candidate symlink mismatch: " + name)
            else:
                if not member.isfile():
                    raise ModemAlignError("candidate member type mismatch: " + name)
                handle = archive.extractfile(member)
                if handle is None:
                    raise ModemAlignError("unreadable candidate member: " + name)
                data = handle.read()
                if sha256_bytes(data) != record["sha256"]:
                    raise ModemAlignError("candidate content mismatch: " + name)
    if seen != set(expected):
        missing = sorted(set(expected) - seen)
        raise ModemAlignError("candidate is missing members: " + ", ".join(missing))
    required_members = {
        "phase-a-core/usr/sbin/ModemManager",
        "phase-a-core/usr/bin/mmcli",
        "phase-a-core/lib/netifd/proto/modemmanager.sh",
        "phase-b-cutover/etc/init.d/e5-sipc-wwan",
        "phase-b-cutover/etc/init.d/t551m-at",
        "phase-b-cutover/usr/libexec/unisoc-modem/t551m-at",
        "projections/activation-network.batch",
    }
    if not required_members <= seen:
        raise ModemAlignError("candidate lacks required staged members")
    return {
        "schema": SCHEMA_VERIFY,
        "status": "verified",
        "candidate": _relative_posix(candidate),
        "archive": _relative_posix(archive_path),
        "archive_sha256": expected_archive_hash,
        "member_count": len(seen),
        "phase_counts": manifest.get("phases"),
        "invariants": manifest.get("invariants"),
        "hardware_verified": False,
    }


def inspect_offline(
    candidate: Path = DEFAULT_CANDIDATE,
    snapshot_path: Path = EVIDENCE,
) -> dict[str, object]:
    verification = verify_candidate(candidate)
    manifest = json.loads(
        (Path(candidate).resolve() / "manifest.json").read_text(encoding="utf-8")
    )
    snapshot = _load_snapshot(Path(snapshot_path))
    report = _activation_report(manifest, snapshot)
    report["candidate_verification"] = verification
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("build", help="build the offline candidate bundle")
    build.add_argument("--output", type=Path, default=DEFAULT_CANDIDATE)
    build.add_argument("--snapshot", type=Path, default=EVIDENCE)
    build.add_argument("--kernel-candidate", type=Path, default=KERNEL_CANDIDATE)
    verify = subparsers.add_parser("verify", help="verify the offline candidate")
    verify.add_argument("--candidate", type=Path, default=DEFAULT_CANDIDATE)
    inspect = subparsers.add_parser(
        "inspect", help="emit the offline activation blocker report"
    )
    inspect.add_argument("--candidate", type=Path, default=DEFAULT_CANDIDATE)
    inspect.add_argument("--snapshot", type=Path, default=EVIDENCE)
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            result = build_candidate(
                args.output, snapshot_path=args.snapshot, kernel_candidate=args.kernel_candidate
            )
            result = {
                "schema": SCHEMA_MANIFEST,
                "status": "built",
                "candidate": result["candidate"],
                "phases": result["phases"],
                "activation": result["activation"],
            }
        elif args.command == "verify":
            result = verify_candidate(args.candidate)
        else:
            result = inspect_offline(args.candidate, snapshot_path=args.snapshot)
    except (ModemAlignError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
