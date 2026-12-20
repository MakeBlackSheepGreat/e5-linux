#!/usr/bin/env python3
"""Build an NX302J-only repair archive for the upstream Bluetooth manager.

The installed service, its RPC helper, and their Python modules remain the
original OpenWrt/Unisoc ones.  This builder changes only ownership metadata:
the three executable entry points are emitted with mode 0755 and OpenWrt start
and stop links are added.  It never runs the service, opens an HCI/UART
device, or carries a second Bluetooth transport.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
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



PROFILE_PATH = 'etc/e5/device-profile'
PROFILE = 'nx302j'
MAX_SOURCE_BYTES = 2 * 1024 * 1024

EXECUTABLES = (
    'usr/sbin/unisoc-bluetooth',
    'usr/libexec/rpcd/unisoc-bluetooth',
    'etc/init.d/unisoc-bluetooth',
)

REQUIRED_SUPPORT = (
    'usr/lib/unisoc-bluetooth/daemon.py',
    'usr/lib/unisoc-bluetooth/transport.py',
    'usr/lib/unisoc-bluetooth/events.uc',
)

SERVICE_LINKS = (
    ('etc/rc.d/S65unisoc-bluetooth', '../init.d/unisoc-bluetooth'),
    ('etc/rc.d/K15unisoc-bluetooth', '../init.d/unisoc-bluetooth'),
)

RPC_METHODS = (
    'status', 'gatt_list', 'templates', 'advertising_list',
    'save', 'power', 'visibility', 'scan', 'pair', 'pair_reply',
    'connect', 'disconnect', 'forget', 'trust', 'read', 'write', 'notify',
    'serial_write', 'spp_services', 'backup', 'restore', 'proxy_key',
    'apply_template', 'import_templates', 'command', 'advertising_save',
    'advertising_delete', 'advertising_start', 'advertising_stop',
)


class RepairError(ValueError):
    """A source root cannot be repaired without replacing upstream content."""


def _regular_file(root: Path, relative: str) -> Path:
    path = root
    for part in relative.split('/'):
        path = path / part
        if path.is_symlink():
            raise RepairError('Refusing symlink in managed source path: ' + relative)
    if not path.is_file():
        raise RepairError('Missing managed source file: ' + relative)
    return path


def _read_text(path: Path, relative: str) -> str:
    data = path.read_bytes()
    if len(data) > MAX_SOURCE_BYTES:
        raise RepairError('Managed source file is unexpectedly large: ' + relative)
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise RepairError('Managed source file is not UTF-8: ' + relative) from exc


def _need(text: str, needle: str, relative: str) -> None:
    if needle not in text:
        raise RepairError(
            'Unexpected upstream implementation in ' + relative + ': missing ' + repr(needle)
        )


def _validate_launcher(text: str) -> None:
    relative = 'usr/sbin/unisoc-bluetooth'
    for needle in (
        '#!/usr/bin/python3',
        "BASE = '/usr/lib/unisoc-bluetooth'",
        "runpy.run_path(BASE + '/daemon.py', run_name='__main__')",
    ):
        _need(text, needle, relative)
    for forbidden in ('btattach', 'mu300-bt-init', 'unisoc-bt-transport', 'hci0'):
        if forbidden in text:
            raise RepairError(
                'Upstream launcher unexpectedly owns controller transport: ' + forbidden
            )


def _validate_rpc(text: str) -> None:
    relative = 'usr/libexec/rpcd/unisoc-bluetooth'
    for needle in (
        '#!/usr/bin/python3',
        "'/run/unisoc-bluetooth/control.sock'",
        'bluetooth_service_unavailable',
    ):
        _need(text, needle, relative)
    for method in RPC_METHODS:
        if not re.search(r"['\"]" + re.escape(method) + r"['\"]", text):
            raise RepairError('RPC method missing from upstream helper: ' + method)
    for forbidden in ('/dev/tty', '/sys/class/bluetooth', 'hciconfig', 'bluetoothctl'):
        if forbidden in text:
            raise RepairError(
                'Upstream RPC helper unexpectedly accesses controller devices: ' + forbidden
            )


def _validate_init(text: str) -> None:
    relative = 'etc/init.d/unisoc-bluetooth'
    for needle in (
        '#!/bin/sh /etc/rc.common',
        'START=65',
        'STOP=15',
        'USE_PROCD=1',
        'procd_set_param command /usr/sbin/unisoc-bluetooth',
        'procd_set_param command /usr/bin/ucode /usr/lib/unisoc-bluetooth/events.uc',
    ):
        _need(text, needle, relative)
    for forbidden in (
        'btattach', 'mu300-bt-init', 'unisoc-bt-transport', 'modprobe',
        'rmmod', 'hciconfig', 'bluetoothctl', 'rfkill',
    ):
        if forbidden in text:
            raise RepairError(
                'Management init unexpectedly changes the controller transport: ' + forbidden
            )


def _validate_profile(root: Path) -> None:
    if not root.is_dir():
        raise RepairError('Base root is not a directory: ' + str(root))
    marker = _regular_file(root, PROFILE_PATH)
    if marker.read_text(encoding='utf-8').strip() != PROFILE:
        raise RepairError('Base root is not an NX302J root: ' + str(root))


def inspect_root(root: Path) -> list[tuple[str, bytes | None, str | None, int]]:
    """Validate the upstream payload and return entries for the delta archive."""
    root = Path(root)
    _validate_profile(root)

    for relative in REQUIRED_SUPPORT:
        _regular_file(root, relative)

    payload: dict[str, bytes] = {}
    texts: dict[str, str] = {}
    for relative in EXECUTABLES:
        path = _regular_file(root, relative)
        data = path.read_bytes()
        if len(data) > MAX_SOURCE_BYTES:
            raise RepairError('Managed source file is unexpectedly large: ' + relative)
        payload[relative] = data
        texts[relative] = _read_text(path, relative)

    _validate_launcher(texts['usr/sbin/unisoc-bluetooth'])
    _validate_rpc(texts['usr/libexec/rpcd/unisoc-bluetooth'])
    _validate_init(texts['etc/init.d/unisoc-bluetooth'])

    # S65/K15 match the upstream init script's START/STOP.  The transport
    # service is deliberately absent: the board already owns hci0 through
    # e5-bt and the manager only talks to BlueZ.
    entries: list[tuple[str, bytes | None, str | None, int]] = []
    for relative in EXECUTABLES:
        entries.append((relative, payload[relative], None, 0o755))
    for relative, target in SERVICE_LINKS:
        entries.append((relative, None, target, 0o777))
    return entries


def _archive_info(name: str, mode: int, size: int = 0, link: str | None = None) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ''
    info.gname = ''
    info.mode = mode
    info.size = size
    if link is not None:
        info.type = tarfile.SYMTYPE
        info.linkname = link
    return info


def build_archive(root: Path, output: Path) -> dict[str, object]:
    """Write a deterministic gzip tar delta without touching the source root."""
    entries = inspect_root(root)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)

    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=output.parent, prefix=output.name + '.', suffix='.tmp', delete=False
        ) as raw:
            temp_name = raw.name
            with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as gz:
                with tarfile.open(fileobj=gz, mode='w', format=tarfile.PAX_FORMAT) as archive:
                    for name, data, link, mode in entries:
                        if link is not None:
                            archive.addfile(_archive_info(name, mode, link=link))
                        else:
                            assert data is not None
                            archive.addfile(_archive_info(name, mode, len(data)), io.BytesIO(data))
            raw.flush()
            os.fsync(raw.fileno())
        _replace_file(temp_name, output)
        temp_name = None
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    return {
        'archive': str(output),
        'sha256': digest,
        'size': output.stat().st_size,
        'files': [
            {'path': name, 'mode': f'{mode:04o}', 'sha256': hashlib.sha256(data).hexdigest()}
            for name, data, link, mode in entries if link is None
        ],
        'symlinks': [
            {'path': name, 'target': link, 'mode': f'{mode:04o}'}
            for name, data, link, mode in entries if link is not None
        ],
        'service_start': 'S65unisoc-bluetooth',
        'service_stop': 'K15unisoc-bluetooth',
        'controller_changes': False,
    }


def verify_archive(path: Path) -> dict[str, object]:
    """Validate the exact shape expected by the board delivery script."""
    expected_files = set(EXECUTABLES)
    expected_links = dict(SERVICE_LINKS)
    found_files: dict[str, int] = {}
    found_links: dict[str, str] = {}
    seen: set[str] = set()

    with tarfile.open(path, mode='r:gz') as archive:
        for member in archive.getmembers():
            name = member.name
            if (
                not name
                or name.startswith('/')
                or '\\' in name
                or '\x00' in name
                or any(part in ('', '.', '..') for part in name.split('/'))
            ):
                raise RepairError('Unsafe archive member: ' + repr(name))
            if name in seen:
                raise RepairError('Duplicate archive member: ' + name)
            seen.add(name)
            if name in expected_files:
                if not member.isfile():
                    raise RepairError('Expected regular file: ' + name)
                if member.mode != 0o755:
                    raise RepairError('Expected mode 0755: ' + name)
                found_files[name] = member.size
            elif name in expected_links:
                if not member.issym():
                    raise RepairError('Expected symlink: ' + name)
                if member.mode != 0o777:
                    raise RepairError('Expected symlink mode 0777: ' + name)
                if member.linkname != expected_links[name]:
                    raise RepairError('Unexpected symlink target: ' + name)
                found_links[name] = member.linkname
            else:
                raise RepairError('Archive contains an unowned path: ' + name)

    if set(found_files) != expected_files or set(found_links) != set(expected_links):
        raise RepairError('Archive is missing required repair entries')
    return {
        'archive': str(path),
        'files': sorted(found_files),
        'symlinks': found_links,
    }


def check_staged_root(root: Path) -> dict[str, object]:
    """Check an extracted Linux root; mode checks require POSIX semantics."""
    root = Path(root)
    inspect_root(root)
    if os.name == 'nt':
        raise RepairError('Mode verification requires the Linux/WSL build root')
    problems: list[str] = []
    for relative in EXECUTABLES:
        mode = stat.S_IMODE((root / relative).stat().st_mode)
        if mode != 0o755:
            problems.append(f'{relative}: mode {mode:04o}, expected 0755')
    for relative, target in SERVICE_LINKS:
        link = root / relative
        if not link.is_symlink() or os.readlink(link) != target:
            problems.append(f'{relative}: symlink to {target} required')
    for relative in ('etc/rc.d',):
        folder = root / relative
        if folder.is_dir():
            for link in folder.glob('*unisoc-bt-transport*'):
                problems.append('Second controller transport must stay disabled: ' + link.name)
    if problems:
        raise RepairError('; '.join(problems))
    return {
        'root': str(root),
        'files': list(EXECUTABLES),
        'symlinks': dict(SERVICE_LINKS),
        'controller_changes': False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    build = subparsers.add_parser('build', help='build the deterministic repair delta')
    build.add_argument('--root', required=True, type=Path, help='extracted NX302J upstream root')
    build.add_argument('--output', required=True, type=Path, help='output .tgz path')
    verify = subparsers.add_parser('verify', help='verify a repair .tgz')
    verify.add_argument('--archive', required=True, type=Path)
    check = subparsers.add_parser('check', help='check a staged Linux root')
    check.add_argument('--root', required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == 'build':
            report = build_archive(args.root, args.output)
        elif args.command == 'verify':
            report = verify_archive(args.archive)
        else:
            report = check_staged_root(args.root)
    except (OSError, RepairError, tarfile.TarError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
