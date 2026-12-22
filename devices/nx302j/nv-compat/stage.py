#!/usr/bin/env python3
"""Stage the NX302J read-only e5-nv RPC compatibility files.

The staging target is an offline NX302J OpenWrt root that already contains the
Changxing60 e5-nv helper and ACL. Only the RPC helper and its ACL are replaced.
This tool does not contact a device, network, ubus, or raw NV partition.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import stat
import sys
import tempfile


HERE = Path(__file__).resolve().parent
PROFILE = 'nx302j'
PROFILE_MARKER = 'etc/e5/device-profile'
RPC_PATH = 'usr/libexec/rpcd/e5-nv'
ACL_PATH = 'usr/share/rpcd/acl.d/e5-nv.json'
READ_ONLY_MARKER = 'etc/e5/nv-read-only'

MAX_HELPER_BYTES = 128 * 1024
MAX_ACL_BYTES = 32 * 1024

_SAFE_NV = runpy.run_path(str(HERE / 'e5_nv.py'))
UPSTREAM_METHODS = _SAFE_NV['METHODS']
ALLOWED_METHODS = set(_SAFE_NV['ALLOWED_METHODS'])

UPSTREAM_READ_METHODS = {'status', 'backups'}
UPSTREAM_WRITE_METHODS = set(UPSTREAM_METHODS).difference(UPSTREAM_READ_METHODS)

UPSTREAM_RPC_MARKERS = (
    '#!/usr/bin/python3',
    "sys.path.insert(0, '/usr/lib/e5')",
    'from nv_persistence import METHODS, NVError, dispatch',
    "if sys.argv[1:] == ['list']:",
    'print(json.dumps(METHODS))',
    'dispatch(sys.argv[2], data)',
)

FORBIDDEN_SAFE_TOKENS = (
    'nv_persistence',
    'nv_writeback',
    'nv_backups',
    'nv_format',
    'nv_opaque',
    '/dev/',
    '/sys/class/block',
    'nr_fixnv',
    'nr_runtimenv',
    'nr_deltanv',
    'calinv',
)


def _normalize_lf(data: bytes) -> bytes:
    return data.replace(b'\r\n', b'\n')


def _decode(data: bytes, label: str, limit: int) -> str:
    if not data or len(data) > limit or b'\x00' in data:
        raise ValueError('Invalid ' + label + ' size or content')
    try:
        return _normalize_lf(data).decode('utf-8')
    except UnicodeDecodeError as error:
        raise ValueError(label + ' is not UTF-8') from error


def _safe_rpc_bytes() -> bytes:
    source = HERE / 'e5_nv.py'
    if not source.is_file():
        raise ValueError('Missing nv-compat source: e5_nv.py')
    data = _normalize_lf(source.read_bytes())
    text = _decode(data, 'safe e5-nv source', MAX_HELPER_BYTES)
    if not text.startswith('#!/usr/bin/python3\n'):
        raise ValueError('Safe e5-nv source has an unexpected shebang')
    for token in FORBIDDEN_SAFE_TOKENS:
        if token in text:
            raise ValueError('Safe e5-nv source contains forbidden token: ' + token)
    if not data.endswith(b'\n'):
        data += b'\n'
    return data


def _safe_acl_bytes() -> bytes:
    source = HERE / 'acl.json'
    if not source.is_file():
        raise ValueError('Missing nv-compat source: acl.json')
    data = _normalize_lf(source.read_bytes())
    parsed = json.loads(_decode(data, 'safe e5-nv ACL', MAX_ACL_BYTES))
    if not isinstance(parsed, dict) or set(parsed) != {'e5-nv'}:
        raise ValueError('Safe ACL must contain only the e5-nv group')
    group = parsed['e5-nv']
    if not isinstance(group, dict):
        raise ValueError('Safe e5-nv ACL group must be an object')
    read_section = group.get('read')
    write_section = group.get('write')
    if not isinstance(read_section, dict) or write_section != {}:
        raise ValueError('Safe ACL must be read-only without write grants')
    if set(read_section) != {'ubus'}:
        raise ValueError('Safe ACL may grant only ubus reads')
    ubus = read_section.get('ubus')
    if not isinstance(ubus, dict) or set(ubus) != {'e5-nv'}:
        raise ValueError('Safe ACL must scope reads to e5-nv')
    methods = ubus.get('e5-nv')
    if (
        not isinstance(methods, list)
        or len(methods) != len(ALLOWED_METHODS)
        or set(methods) != ALLOWED_METHODS
    ):
        raise ValueError('Safe ACL method list does not match the read-only whitelist')
    if not data.endswith(b'\n'):
        data += b'\n'
    return data


def _validate_upstream_rpc(raw: bytes) -> None:
    text = _decode(raw, 'upstream e5-nv RPC', MAX_HELPER_BYTES)
    for marker in UPSTREAM_RPC_MARKERS:
        if text.count(marker) != 1:
            raise ValueError(
                'Unrecognized upstream e5-nv RPC layout: missing '
                + repr(marker)
            )


def _validate_upstream_acl(raw: bytes) -> None:
    parsed = json.loads(_decode(raw, 'upstream e5-nv ACL', MAX_ACL_BYTES))
    if not isinstance(parsed, dict) or not isinstance(parsed.get('e5-nv'), dict):
        raise ValueError('Unrecognized upstream e5-nv ACL group')
    group = parsed['e5-nv']
    try:
        read_methods = group['read']['ubus']['e5-nv']
        write_methods = group['write']['ubus']['e5-nv']
    except (KeyError, TypeError) as error:
        raise ValueError('Upstream e5-nv ACL lacks RPC method lists') from error
    if (
        not isinstance(read_methods, list)
        or len(read_methods) != len(UPSTREAM_READ_METHODS)
        or set(read_methods) != UPSTREAM_READ_METHODS
    ):
        raise ValueError('Unrecognized upstream e5-nv read method list')
    if (
        not isinstance(write_methods, list)
        or len(write_methods) != len(UPSTREAM_WRITE_METHODS)
        or set(write_methods) != UPSTREAM_WRITE_METHODS
    ):
        raise ValueError('Unrecognized upstream e5-nv write method list')
    if set(read_methods) | set(write_methods) != set(UPSTREAM_METHODS):
        raise ValueError('Upstream ACL methods do not match the e5-nv schema')


def _relative(name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        raise ValueError('Unsafe offline-root path: ' + name)
    return path


def _inside(root: Path, name: str) -> Path:
    relative = _relative(name)
    return root.joinpath(*relative.parts)


def _check_components(root: Path, name: str, *, output: bool) -> Path:
    relative = _relative(name)
    path = _inside(root, name)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError('Refusing symlink in offline-root path: ' + name)
        if current.exists() and not current.is_dir():
            raise ValueError('Offline-root path is not a directory: ' + name)
    if path.is_symlink():
        raise ValueError('Refusing to replace symlink at ' + name)
    if output and path.exists() and not path.is_file():
        raise ValueError('Refusing to replace non-file at ' + name)
    resolved = path.resolve(strict=False)
    if resolved != root and not resolved.is_relative_to(root):
        raise ValueError('Path escapes offline root: ' + name)
    return path


def _check_root(root: Path | str) -> Path:
    resolved = Path(root).resolve()
    if resolved == Path(resolved.anchor):
        raise ValueError(
            'Refusing to stage the host filesystem root; use an offline root'
        )
    marker = _check_components(resolved, PROFILE_MARKER, output=False)
    if not marker.is_file():
        raise ValueError('Missing offline NX302J profile: ' + PROFILE_MARKER)
    try:
        profile = marker.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError) as error:
        raise ValueError('Cannot read offline NX302J profile') from error
    if profile != PROFILE:
        raise ValueError(
            'Offline root profile is ' + (profile or '<empty>')
            + ', expected ' + PROFILE
        )
    return resolved


def _read_input(root: Path, name: str, limit: int) -> bytes:
    path = _check_components(root, name, output=False)
    if not path.is_file():
        raise ValueError('Missing offline-root input: ' + name)
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ValueError('Cannot read offline-root input ' + name) from error
    if not data or len(data) > limit:
        raise ValueError('Offline-root input has invalid size: ' + name)
    return data


def _ensure_parent(root: Path, name: str) -> Path:
    relative = _relative(name)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError('Refusing symlink in offline-root path: ' + name)
        if current.exists():
            if not current.is_dir():
                raise ValueError('Offline-root path is not a directory: ' + name)
            continue
        current.mkdir()
        if os.name != 'nt':
            os.chmod(current, 0o755)
    return current


def _write_if_changed(root: Path, name: str, data: bytes, mode: int) -> bool:
    path = _check_components(root, name, output=True)
    if path.is_file():
        if path.read_bytes() == data:
            if os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
                path.chmod(mode)
                return True
            return False
    parent = _ensure_parent(root, name)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.', suffix='.nv-compat.tmp', dir=str(parent),
    )
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        try:
            os.replace(temporary, path)
        except OSError:
            if os.name != 'nt':
                raise
            path.write_bytes(data)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def _outputs() -> dict[str, tuple[bytes, int]]:
    return {
        RPC_PATH: (_safe_rpc_bytes(), 0o755),
        ACL_PATH: (_safe_acl_bytes(), 0o644),
        READ_ONLY_MARKER: (b'read-only\n', 0o644),
    }


def _validate_existing_for_stage(root: Path, outputs: dict[str, tuple[bytes, int]]) -> None:
    rpc = _read_input(root, RPC_PATH, MAX_HELPER_BYTES)
    if _normalize_lf(rpc) != outputs[RPC_PATH][0]:
        _validate_upstream_rpc(rpc)
    acl = _read_input(root, ACL_PATH, MAX_ACL_BYTES)
    if _normalize_lf(acl) != outputs[ACL_PATH][0]:
        _validate_upstream_acl(acl)


def stage(root: Path | str) -> dict:
    """Replace the upstream e5-nv RPC and ACL inside an offline NX302J root."""
    resolved = _check_root(root)
    outputs = _outputs()
    _validate_existing_for_stage(resolved, outputs)
    for name in outputs:
        _check_components(resolved, name, output=True)
    changed = []
    for name, (data, mode) in outputs.items():
        if _write_if_changed(resolved, name, data, mode):
            changed.append(name)
    return {
        'root': str(resolved),
        'files': tuple(outputs),
        'changed': tuple(changed),
        'mode': 'read-only-status',
        'disabled_methods': tuple(
            method for method in UPSTREAM_METHODS if method not in ALLOWED_METHODS
        ),
    }


def check(root: Path | str) -> dict:
    """Verify the staged NX302J e5-nv files without modifying the root."""
    resolved = _check_root(root)
    outputs = _outputs()
    issues = []
    for name, (data, mode) in outputs.items():
        path = _check_components(resolved, name, output=True)
        if not path.is_file():
            issues.append('missing:' + name)
            continue
        try:
            current = path.read_bytes()
        except OSError:
            issues.append('unreadable:' + name)
            continue
        if current != data:
            issues.append('mismatch:' + name)
        elif os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
            issues.append('mode:' + name)
    return {
        'root': str(resolved),
        'files': tuple(outputs),
        'issues': tuple(issues),
        'mode': 'read-only-status',
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--root',
        required=True,
        type=Path,
        help='existing NX302J OpenWrt offline root',
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='verify the managed files without writing',
    )
    args = parser.parse_args(argv)
    try:
        report = check(args.root) if args.check else stage(args.root)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
        print('nv-compat: ' + str(error), file=sys.stderr)
        return 2
    if args.check:
        if report['issues']:
            print(
                'NX302J e5-nv compatibility check failed: files='
                + str(len(report['files'])) + ' issues='
                + ','.join(report['issues']),
                file=sys.stderr,
            )
            return 2
        print(
            'NX302J e5-nv compatibility check passed: files='
            + str(len(report['files'])) + ' mode=' + report['mode']
        )
        return 0
    print(
        'NX302J e5-nv compatibility staged: files='
        + str(len(report['files']))
        + ' changed=' + ('yes' if report['changed'] else 'no')
        + ' mode=' + report['mode']
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
