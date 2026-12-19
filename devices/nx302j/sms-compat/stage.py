#!/usr/bin/env python3
"""Stage the NX302J thin e5-sms RPC compatibility files offline.

Only two managed files are replaced in an existing NX302J OpenWrt root:

* usr/share/rpcd/ucode/e5-sms.uc
* usr/share/rpcd/acl.d/luci-app-e5-sms.json

The tool never contacts a device, ubus, rpcd, network, or modem. It validates
the offline root, the existing upstream or already-deployed files, writes
atomically, and emits JSON reports for both staging and --check.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


HERE = Path(__file__).resolve().parent
PROFILE = 'nx302j'
PROFILE_MARKER = 'etc/e5/device-profile'
RPC_PATH = 'usr/share/rpcd/ucode/e5-sms.uc'
ACL_PATH = 'usr/share/rpcd/acl.d/luci-app-e5-sms.json'
RPC_MODE = 0o644
ACL_MODE = 0o644

MAX_RPC_BYTES = 64 * 1024
MAX_ACL_BYTES = 32 * 1024

TEMPLATE_MARKER = '// NX302J_E5_SMS_COMPAT_V1:'
UPSTREAM_RPC_SHA256 = (
    'fdf11c74c970c63352669f5ff587338137cab3e2c37e5ddf4a0f7cfce681a053'
)
UPSTREAM_ACL_SHA256 = (
    '1c81c2e2165cb4f1cb9dfe36c6a37fcd157daab2801af619c61d329168b0ad82'
)

RPC_TEMPLATE_MARKERS = (
    '// NX302J_E5_SMS_COMPAT_V1:',
    "import * as fs from 'fs';",
    "import { connect } from 'ubus';",
    "import * as uloop from 'uloop';",
    "'e5-sms': {",
    'list: {',
    'sim: {',
    'switch_card: {',
    'send: {',
    'delete: {',
    'forward_test: {',
    'forward_log: {',
)

FORBIDDEN_RPC_TOKENS = (
    'system(',
    'popen(',
    'logger ',
    'writefile(',
    'unlink(',
)

EXPECTED_ACL = {
    'luci-app-e5-sms': {
        'description': (
            "Grant access to the E5's text messages (read, send, delete, the forward)"
        ),
        'read': {
            'ubus': {
                'e5-sms': ['list', 'sim', 'forward_log'],
            },
            'uci': ['e5-notify'],
        },
        'write': {
            'ubus': {
                'e5-sms': ['send', 'delete', 'switch_card', 'forward_test'],
            },
            'uci': ['e5-notify'],
        },
    },
}


def _normalize_lf(data: bytes) -> bytes:
    return data.replace(b'\r\n', b'\n')


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode(data: bytes, label: str, limit: int) -> str:
    if not data or len(data) > limit or b'\x00' in data:
        raise ValueError('Invalid ' + label + ' size or content')
    try:
        return _normalize_lf(data).decode('utf-8')
    except UnicodeDecodeError as error:
        raise ValueError(label + ' is not UTF-8') from error


def _read_template(name: str, limit: int) -> bytes:
    source = HERE / name
    if source.is_symlink() or not source.is_file():
        raise ValueError('Missing sms-compat source: ' + name)
    try:
        return _normalize_lf(source.read_bytes())
    except OSError as error:
        raise ValueError('Cannot read sms-compat source: ' + name) from error


def _safe_rpc_bytes() -> bytes:
    data = _read_template('e5-sms.uc', MAX_RPC_BYTES)
    text = _decode(data, 'sms-compat e5-sms RPC', MAX_RPC_BYTES)
    if text.count(TEMPLATE_MARKER) != 1:
        raise ValueError('sms-compat e5-sms RPC marker mismatch')
    for marker in RPC_TEMPLATE_MARKERS:
        if text.count(marker) != 1:
            raise ValueError(
                'sms-compat e5-sms RPC layout mismatch: ' + repr(marker)
            )
    for token in FORBIDDEN_RPC_TOKENS:
        if token in text:
            raise ValueError(
                'sms-compat e5-sms RPC contains forbidden token: ' + token
            )
    if not data.endswith(b'\n'):
        data += b'\n'
    return data


def _safe_acl_bytes() -> bytes:
    data = _read_template('acl.json', MAX_ACL_BYTES)
    text = _decode(data, 'sms-compat ACL', MAX_ACL_BYTES)
    parsed = json.loads(text)
    if parsed != EXPECTED_ACL:
        raise ValueError('sms-compat ACL does not match the upstream e5-sms ACL')
    if _sha256(data) != UPSTREAM_ACL_SHA256:
        raise ValueError('sms-compat ACL bytes differ from the pinned upstream ACL')
    if not data.endswith(b'\n'):
        data += b'\n'
    return data


def _validate_upstream_rpc(raw: bytes) -> None:
    data = _normalize_lf(raw)
    _decode(data, 'upstream e5-sms RPC', MAX_RPC_BYTES)
    if _sha256(data) != UPSTREAM_RPC_SHA256:
        raise ValueError(
            'Unrecognized existing e5-sms RPC; refusing to overwrite it'
        )


def _validate_upstream_acl(raw: bytes) -> None:
    data = _normalize_lf(raw)
    text = _decode(data, 'upstream e5-sms ACL', MAX_ACL_BYTES)
    parsed = json.loads(text)
    if parsed != EXPECTED_ACL or _sha256(data) != UPSTREAM_ACL_SHA256:
        raise ValueError(
            'Unrecognized existing e5-sms ACL; refusing to overwrite it'
        )


def _relative(name: str) -> Path:
    path = Path(name)
    if (
        path.is_absolute()
        or path.anchor
        or path.drive
        or '..' in path.parts
        or not path.parts
    ):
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
    candidate = Path(root)
    if not candidate.is_dir():
        raise ValueError('Offline root is not a directory')
    resolved = candidate.resolve()
    if resolved.parent == resolved:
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


def _outputs() -> dict[str, tuple[bytes, int]]:
    return {
        RPC_PATH: (_safe_rpc_bytes(), RPC_MODE),
        ACL_PATH: (_safe_acl_bytes(), ACL_MODE),
    }


def _classify_existing(
    root: Path,
    name: str,
    data: bytes,
    limit: int,
    validator,
) -> str:
    current = _read_input(root, name, limit)
    normalized = _normalize_lf(current)
    if normalized == data:
        return 'deployed'
    validator(current)
    return 'upstream'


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
        prefix='.' + path.name + '.',
        suffix='.sms-compat.tmp',
        dir=str(parent),
    )
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def _preconditions(root: Path, outputs: dict[str, tuple[bytes, int]]) -> None:
    for name, (data, _mode) in outputs.items():
        if name == RPC_PATH:
            _classify_existing(
                root, name, data, MAX_RPC_BYTES, _validate_upstream_rpc
            )
        else:
            _classify_existing(
                root, name, data, MAX_ACL_BYTES, _validate_upstream_acl
            )


def stage(root: Path | str) -> dict:
    """Replace the two managed e5-sms files in an offline NX302J root."""
    resolved = _check_root(root)
    outputs = _outputs()
    _preconditions(resolved, outputs)
    changed = []
    for name, (data, mode) in outputs.items():
        if _write_if_changed(resolved, name, data, mode):
            changed.append(name)
    return {
        'ok': True,
        'mode': 'stage',
        'root': str(resolved),
        'files': list(outputs),
        'changed': changed,
    }


def check(root: Path | str) -> dict:
    """Verify the staged e5-sms files without modifying the offline root."""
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
            normalized = _normalize_lf(current)
            try:
                if normalized == data:
                    issues.append('mismatch:' + name)
                elif name == RPC_PATH:
                    _validate_upstream_rpc(current)
                    issues.append('pending:' + name)
                else:
                    _validate_upstream_acl(current)
                    issues.append('pending:' + name)
            except (ValueError, UnicodeError, json.JSONDecodeError):
                issues.append('unrecognized:' + name)
        elif os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
            issues.append('mode:' + name)
    return {
        'ok': not issues,
        'mode': 'check',
        'root': str(resolved),
        'files': list(outputs),
        'issues': issues,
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
        payload = {
            'ok': False,
            'mode': 'check' if args.check else 'stage',
            'error': str(error),
        }
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    if args.check and not report['ok']:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
