#!/usr/bin/env python3
"""Stage the pinned UFI-TOOLS OpenWrt plugin into an offline NX302J root."""
from __future__ import annotations

from pathlib import Path
import hashlib
import os
import stat
import struct

TOP = Path(__file__).resolve().parents[2]
PLUGIN = TOP / 'third_party/ufi-tools-openwrt'
PLUGIN_COMMIT = '7f725a2e58d9e86c6fbb98b637b8cbbdf7b66eca'
PLUGIN_FILES_SHA256 = '8f5b65a20efb6d2dd8b1c9c8a1586a5e7ca9761a913a3f55f1ee0ea32504c3f0'

EXECUTABLE_FILES = {
    'etc/init.d/ufi-tools',
    'etc/uci-defaults/95-ufi-tools',
    'usr/libexec/ufi-tools/daemon.uc',
    'usr/libexec/ufi-tools/vroot-mgr',
    'usr/share/ufi-tools/www/cgi-bin/ufi-api',
}
EXECUTABLE_DIRS = (
    'usr/libexec/ufi-tools/shims',
    'usr/libexec/ufi-tools/bin',
    'usr/libexec/ufi-tools/bionic/bin',
)
PRIVATE_FILES = {'etc/config/ufi_tools'}
RC_LINKS = (
    ('etc/rc.d/S92ufi-tools', '../init.d/ufi-tools'),
    ('etc/rc.d/K15ufi-tools', '../init.d/ufi-tools'),
)


def _canonical(data: bytes) -> bytes:
    return data.replace(b'\r\n', b'\n') if b'\0' not in data else data


def _files_digest(source: Path) -> str:
    h = hashlib.sha256()
    files = sorted(path for path in source.rglob('*') if path.is_file())
    for path in files:
        relative = path.relative_to(source).as_posix()
        h.update(relative.encode('utf-8'))
        h.update(b'\0')
        h.update(hashlib.sha256(_canonical(path.read_bytes())).digest())
    return h.hexdigest()


def _safe_target(root: Path, relative: str) -> Path:
    parts = Path(relative).parts
    if not parts or any(part in ('', '.', '..') for part in parts):
        raise ValueError('Unsafe UFI-TOOLS target path: ' + relative)
    current = root
    for part in parts[:-1]:
        current = current / part
        if os.path.lexists(current):
            mode = os.lstat(current).st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise ValueError('Unsafe UFI-TOOLS parent path: /' + relative)
        else:
            current.mkdir()
    target = current / parts[-1]
    if os.path.lexists(target):
        mode = os.lstat(target).st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            raise ValueError('UFI-TOOLS target is not a regular file: /' + relative)
    return target


def _write(root: Path, relative: str, data: bytes, mode: int) -> bool:
    target = _safe_target(root, relative)
    if target.is_file() and target.read_bytes() == data:
        if os.name != 'nt' and stat.S_IMODE(target.stat().st_mode) != mode:
            target.chmod(mode)
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.ufi-tmp')
    temporary.write_bytes(data)
    temporary.chmod(mode)
    try:
        temporary.replace(target)
    except OSError:
        if os.name != 'nt':
            raise
        target.write_bytes(temporary.read_bytes())
        target.chmod(mode)
        temporary.unlink(missing_ok=True)
    return True


def _ensure_link(root: Path, relative: str, target_text: str) -> bool:
    parts = Path(relative).parts
    if not parts or any(part in ('', '.', '..') for part in parts):
        raise ValueError('Unsafe UFI-TOOLS service link path: ' + relative)
    current = root
    for part in parts[:-1]:
        current = current / part
        if os.path.lexists(current):
            mode = os.lstat(current).st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise ValueError('Unsafe UFI-TOOLS service link parent: /' + relative)
        else:
            current.mkdir()
    target = current / parts[-1]
    if os.path.lexists(target):
        if (not target.is_symlink()
                or os.readlink(target).replace('\\', '/') != target_text):
            raise ValueError('UFI-TOOLS service link conflict: /' + relative)
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(target_text)
    return True


def _validate_vroot(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError('ufi-vroot binary is unavailable')
    data = path.read_bytes()
    if (len(data) < 64 or data[:4] != b'\x7fELF' or data[4] != 2
            or data[5] != 1 or struct.unpack_from('<H', data, 18)[0] != 183):
        raise ValueError('ufi-vroot is not an executable aarch64 ELF')
    return data


def stage(root: str | Path, vroot_bin: str | Path,
          plugin: str | Path = PLUGIN) -> dict:
    root = Path(root).resolve()
    source = Path(plugin).resolve() / 'files'
    if not root.is_dir() or not source.is_dir():
        raise ValueError('UFI-TOOLS offline root or plugin source is missing')
    if (root / 'etc/e5/device-profile').read_text(encoding='utf-8').strip() != 'nx302j':
        raise ValueError('UFI-TOOLS staging profile belongs to another board')
    if any(path.is_symlink() for path in source.rglob('*')):
        raise ValueError('UFI-TOOLS plugin source contains a symlink')
    if _files_digest(source) != PLUGIN_FILES_SHA256:
        raise ValueError('UFI-TOOLS source tree hash mismatch')
    binary = _validate_vroot(Path(vroot_bin))
    changed = []
    files = 0
    for path in sorted(source.rglob('*')):
        if not path.is_file():
            continue
        files += 1
        relative = path.relative_to(source).as_posix()
        mode = 0o755 if relative in EXECUTABLE_FILES or any(
            relative.startswith(directory + '/') for directory in EXECUTABLE_DIRS
        ) else 0o600 if relative in PRIVATE_FILES else 0o644
        if relative == 'etc/config/ufi_tools':
            existing = root / relative
            if existing.is_file() and not existing.is_symlink():
                continue
        data = _canonical(path.read_bytes())
        if _write(root, relative, data, mode):
            changed.append(relative)
    if _write(root, 'usr/bin/ufi-vroot', binary, 0o755):
        changed.append('usr/bin/ufi-vroot')
    state = root / 'etc/ufi-tools'
    uploads = state / 'uploads'
    for directory in (state, uploads):
        if os.path.lexists(directory):
            if directory.is_symlink() or not directory.is_dir():
                raise ValueError('Unsafe UFI-TOOLS state directory: ' + str(directory))
        else:
            directory.mkdir(parents=True)
        directory.chmod(0o700)
    for relative, target in RC_LINKS:
        if _ensure_link(root, relative, target):
            changed.append(relative)
    return {
        'status': 'integrated',
        'plugin_commit': PLUGIN_COMMIT,
        'root': str(root),
        'files': files + 1,
        'changed': tuple(changed),
        'vroot_sha256': hashlib.sha256(binary).hexdigest(),
    }


if __name__ == '__main__':
    import argparse
    import runpy
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--plugin', type=Path, default=PLUGIN)
    parser.add_argument('--vroot-bin', type=Path)
    args = parser.parse_args()
    vroot = args.vroot_bin
    if vroot is None:
        vroot = runpy.run_path(
            str(TOP / 'tools/build-ufi-vroot.py'))['build']()
    print(stage(args.root, vroot, args.plugin))
