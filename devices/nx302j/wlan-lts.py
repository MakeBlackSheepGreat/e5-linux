#!/usr/bin/env python3
"""Restore NX302J 6.18 WLAN module autoload after WCN/Bluetooth readiness.

The historical 7.2.8 bring-up loaded ``wcn_bsp``, then ``sprdbt_tty`` so the
Bluetooth channels were registered, and only then ``sprd_wlan_combo`` so WLAN
power-on and firmware download happened after that registration.

This offline staging helper keeps that ordering through OpenWrt's filename
ordered ``etc/modules.d`` autoload mechanism.  It requires the existing
``etc/modules.d/00-nx302j-bt`` file to load ``wcn_bsp`` followed by
``sprdbt_tty``, then ensures one ``sprd_wlan_combo`` entry exists in a later
file.  When no entry exists it creates the managed
``etc/modules.d/50-nx302j-wlan`` file.  An existing later WLAN autoload file is
preserved as the provider instead of creating a duplicate entry.

Early, boot-directory, duplicate, ambiguous, symlinked managed paths and
out-of-root paths are rejected before any write.  The tool only reads and
writes files below an offline NX302J root.  It runs no shell, network, or
device commands, and hardware acceptance remains a separate check.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path, PurePosixPath
import stat
import sys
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


PROFILE = 'nx302j'
PROFILE_MARKER = Path('etc/e5/device-profile')
MODULE_DIR = Path('etc/modules.d')
BOOT_MODULE_DIR = Path('etc/modules-boot.d')
BT_MODULE_FILE = MODULE_DIR / '00-nx302j-bt'
WLAN_MODULE_FILE = MODULE_DIR / '50-nx302j-wlan'

BT_MODULES = ('wcn_bsp', 'sprdbt_tty')
WLAN_MODULE = 'sprd_wlan_combo'
MODULE_ORDER = (*BT_MODULES, WLAN_MODULE)
CRITICAL_MODULES = frozenset(MODULE_ORDER)

WLAN_MODULE_TEXT = (
    '# NX302J 6.18 WLAN (managed by wlan-lts.py; load after 00-nx302j-bt)\n'
    'sprd_wlan_combo\n'
)


def _inside(root, relative):
    path = root / relative
    resolved = path.resolve(strict=False)
    if resolved != root and not resolved.is_relative_to(root):
        raise ValueError('Path escapes offline root: ' + Path(relative).as_posix())
    return path


def _check_root(root):
    root = Path(root).resolve()
    if root == Path(root.anchor):
        raise ValueError('Refusing to stage the host filesystem root; use an offline root directory')
    marker = _inside(root, PROFILE_MARKER)
    if marker.is_symlink() or not marker.is_file():
        raise ValueError('Missing offline NX302J profile: ' + PROFILE_MARKER.as_posix())
    try:
        value = marker.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError('Cannot read offline NX302J profile: ' + str(exc)) from exc
    if value != PROFILE:
        raise ValueError('Offline root profile is ' + (value or '<empty>') + ', expected ' + PROFILE)
    return root


def _critical_modules(path, label):
    """Return critical WCN modules in file order, ignoring comments."""
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError as exc:
        raise ValueError('Cannot read module autoload file ' + label + ': ' + str(exc)) from exc
    modules = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        directive = raw.split('#', 1)[0].strip()
        if not directive:
            continue
        found = []
        for token in directive.split():
            if '=' in token:
                continue
            name = PurePosixPath(token).name
            if name.endswith('.ko'):
                name = name[:-3]
            if name in CRITICAL_MODULES:
                found.append(name)
        if len(found) > 1:
            raise ValueError(
                'Module autoload line combines ordered WCN modules ('
                + ', '.join(found) + '): '
                + f'{label}:{line_number}'
            )
        if found:
            modules.append(found[0])
    return modules


def _ensure_directory(root, relative, *, required):
    path = _inside(root, relative)
    label = relative.as_posix()
    if path.exists() or path.is_symlink():
        if not path.is_dir():
            raise ValueError('Module autoload path is not a directory: ' + label)
    elif required:
        raise ValueError('Missing NX302J module autoload directory: ' + label)
    return path


def _scan_layout(root, *, allow_missing_wlan):
    if WLAN_MODULE_FILE.name <= BT_MODULE_FILE.name:
        raise RuntimeError('Managed WLAN autoload file must sort after the Bluetooth module file')

    bt_path = _inside(root, BT_MODULE_FILE)
    if bt_path.is_symlink() or not bt_path.is_file():
        raise ValueError(
            'Missing NX302J Bluetooth module autoload file: ' + BT_MODULE_FILE.as_posix()
        )
    module_dir = _ensure_directory(root, MODULE_DIR, required=True)
    bt_entries = _critical_modules(bt_path, BT_MODULE_FILE.as_posix())
    if bt_entries != list(BT_MODULES):
        found = ' -> '.join(bt_entries) if bt_entries else '<none>'
        raise ValueError(
            'NX302J Bluetooth module autoload must load wcn_bsp then sprdbt_tty '
            'exactly once; found: ' + found
        )

    target = _inside(root, WLAN_MODULE_FILE)
    if target.is_symlink():
        raise ValueError(
            'Refusing symlink at managed WLAN module autoload file: '
            + WLAN_MODULE_FILE.as_posix()
        )
    if target.exists() and not target.is_file():
        raise ValueError(
            'Managed WLAN module autoload path is not a regular file: '
            + WLAN_MODULE_FILE.as_posix()
        )
    if target.is_file():
        try:
            actual = target.read_bytes()
        except OSError as exc:
            raise ValueError('Cannot read managed WLAN module autoload file: ' + str(exc)) from exc
        if actual != WLAN_MODULE_TEXT.encode('utf-8'):
            raise ValueError(
                'Unexpected content in managed WLAN module autoload file: '
                + WLAN_MODULE_FILE.as_posix()
            )

    wlan_sites = []
    for entry in sorted(module_dir.iterdir(), key=lambda item: item.name):
        _inside(root, entry.relative_to(root))
        if entry.is_dir() or not entry.is_file():
            continue
        if entry.name == BT_MODULE_FILE.name:
            continue
        label = entry.relative_to(root).as_posix()
        for name in _critical_modules(entry, label):
            if name in BT_MODULES:
                raise ValueError(
                    'Module autoload file duplicates NX302J Bluetooth dependency '
                    + name + ': ' + label
                )
            if name == WLAN_MODULE:
                wlan_sites.append((entry, label))

    boot_dir = _ensure_directory(root, BOOT_MODULE_DIR, required=False)
    if boot_dir.is_dir():
        for entry in sorted(boot_dir.iterdir(), key=lambda item: item.name):
            _inside(root, entry.relative_to(root))
            if entry.is_dir() or not entry.is_file():
                continue
            label = entry.relative_to(root).as_posix()
            critical = _critical_modules(entry, label)
            if critical:
                raise ValueError(
                    'Boot module autoload file loads WCN/WLAN modules before the NX302J '
                    'Bluetooth autoload order: ' + label
                )

    for entry, label in wlan_sites:
        if entry.name <= BT_MODULE_FILE.name:
            raise ValueError(
                'WLAN module autoload file sorts before NX302J Bluetooth autoload: ' + label
            )
    if len(wlan_sites) > 1:
        raise ValueError(
            'Duplicate sprd_wlan_combo autoload entries: '
            + ', '.join(label for _, label in wlan_sites)
        )

    provider = wlan_sites[0][0] if wlan_sites else None
    if provider is None and not allow_missing_wlan:
        raise ValueError(
            'Missing NX302J WLAN module autoload after ' + BT_MODULE_FILE.as_posix()
        )

    return {
        'bt_file': BT_MODULE_FILE.as_posix(),
        'wlan_provider': (
            provider.relative_to(root).as_posix() if provider is not None else None
        ),
        'managed': provider is not None and provider == target,
        'module_order': list(MODULE_ORDER),
    }


def _write_if_changed(path, data, mode):
    if path.is_symlink():
        raise ValueError(
            'Refusing to replace symlink at ' + WLAN_MODULE_FILE.as_posix()
        )
    if path.exists():
        if not path.is_file():
            raise ValueError(
                'Refusing to replace non-file at ' + WLAN_MODULE_FILE.as_posix()
            )
        if path.read_bytes() != data:
            raise ValueError(
                'Unexpected content in managed WLAN module autoload file: '
                + WLAN_MODULE_FILE.as_posix()
            )
        if os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
            path.chmod(mode)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.',
        suffix='.tmp',
        dir=str(path.parent),
    )
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
        os.chmod(temporary, mode)
        _replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def check(root):
    """Read-only verification of the NX302J WLAN autoload ordering."""
    root = _check_root(root)
    return _scan_layout(root, allow_missing_wlan=False)


def stage(root):
    """Create the managed WLAN autoload file when no later provider exists."""
    root = _check_root(root)
    before = _scan_layout(root, allow_missing_wlan=True)
    changed = False
    if before['wlan_provider'] is None:
        target = _inside(root, WLAN_MODULE_FILE)
        changed = _write_if_changed(target, WLAN_MODULE_TEXT.encode('utf-8'), 0o644)
    report = _scan_layout(root, allow_missing_wlan=False)
    return {**report, 'changed': changed}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path, help='offline NX302J root directory')
    parser.add_argument('--check', action='store_true', help='verify only; do not modify the root')
    args = parser.parse_args(argv)
    try:
        if args.check:
            report = check(args.root)
            action = 'check passed'
        else:
            report = stage(args.root)
            action = 'staged'
    except (ValueError, OSError) as exc:
        print('error: ' + str(exc), file=sys.stderr)
        return 2
    order = ' -> '.join(report['module_order'])
    managed = 'yes' if report['managed'] else 'no'
    changed = ''
    if not args.check:
        changed = ' changed=' + ('yes' if report['changed'] else 'no')
    print(
        f'NX302J WLAN autoload {action}: provider={report["wlan_provider"]} '
        f'managed={managed} order={order}{changed}'
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
