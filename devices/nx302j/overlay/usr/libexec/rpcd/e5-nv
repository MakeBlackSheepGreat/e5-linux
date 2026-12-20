#!/usr/bin/python3
"""Read-only NX302J compatibility endpoint for the upstream e5-nv RPC.

The method schema matches Changxing60 e5-nv. Only status metadata is served.
Write, backup, restore, calibration, identity and download calls are rejected
before any filesystem access.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import re
import stat
import sys


METHODS = {
    'status': {},
    'preview': {'direction': ''},
    'sync': {
        'direction': '',
        'token': '',
        'confirmation': '',
        'conflict_ack': False,
    },
    'backups': {},
    'delete_backup': {'id': '', 'confirmation': ''},
    'compress_backup': {'id': '', 'confirmation': ''},
    'manual_backup': {},
    'prepare_download': {'id': ''},
}

ALLOWED_METHODS = frozenset(('status',))
DISABLED_METHODS = frozenset(METHODS).difference(ALLOWED_METHODS)
READ_ONLY_ERROR = 'nv_read_only'
REQUEST_LIMIT = 4096
MAX_METADATA_BYTES = 65536

PROFILE_PATTERN = re.compile(r'[a-z0-9][a-z0-9._-]{0,31}\Z', re.ASCII)
ERROR_PATTERN = re.compile(r'nv_[a-z0-9_]{1,63}\Z', re.ASCII)
JOB_ID_PATTERN = re.compile(r'[0-9a-f]{24}\Z', re.ASCII)
BOOT_ID_PATTERN = re.compile(r'[0-9a-fA-F-]{8,64}\Z', re.ASCII)

KNOWN_STATES = frozenset(('queued', 'running', 'complete', 'failed'))
KNOWN_PHASES = frozenset((
    'checking',
    'preparing',
    'stop',
    'backup',
    'stage',
    'commit',
    'exporting',
    'write-backup',
    'write-primary',
    'write-calibration',
))


class MetadataError(RuntimeError):
    pass


def _lstat_path(root: Path, relative: str) -> tuple[Path | None, os.stat_result | None]:
    current = Path(root)
    for part in relative.split('/'):
        if not part or part in ('.', '..'):
            raise MetadataError('nv_unsafe_path')
        current = current / part
        try:
            info = os.lstat(current)
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ENOTDIR):
                return None, None
            raise MetadataError('nv_state_unavailable') from error
        if stat.S_ISLNK(info.st_mode):
            raise MetadataError('nv_unsafe_path')
    return current, info


def _read_metadata(root: Path, relative: str, limit: int) -> bytes | None:
    path, info = _lstat_path(root, relative)
    if path is None or info is None:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise MetadataError('nv_unsafe_path')
    flags = os.O_RDONLY
    flags |= getattr(os, 'O_BINARY', 0)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR):
            return None
        if error.errno == errno.ELOOP:
            raise MetadataError('nv_unsafe_path') from error
        raise MetadataError('nv_state_unavailable') from error
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise MetadataError('nv_unsafe_path')
        chunks = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(remaining, 4096))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    except OSError as error:
        raise MetadataError('nv_state_unavailable') from error
    finally:
        os.close(descriptor)
    data = b''.join(chunks)
    if len(data) > limit:
        raise MetadataError('nv_state_unavailable')
    return data


def _read_text(root: Path, relative: str, limit: int) -> str | None:
    data = _read_metadata(root, relative, limit)
    if data is None:
        return None
    try:
        return data.decode('utf-8').strip()
    except UnicodeDecodeError as error:
        raise MetadataError('nv_state_unavailable') from error


def _read_json(root: Path, relative: str, limit: int = MAX_METADATA_BYTES) -> dict | None:
    data = _read_metadata(root, relative, limit)
    if data is None:
        return None
    try:
        value = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _safe_profile(root: Path, issues: list[str]) -> str:
    try:
        value = _read_text(root, 'etc/e5/device-profile', 64)
    except MetadataError as error:
        issues.append(str(error))
        return ''
    if value is None or PROFILE_PATTERN.fullmatch(value) is None:
        return ''
    return value


def _safe_firmware_slot(root: Path, issues: list[str]) -> str:
    try:
        policy = _read_text(root, 'etc/e5/modem-slot', 16)
    except MetadataError as error:
        issues.append(str(error))
        return ''
    if policy in ('a', 'b'):
        return policy
    if policy is not None:
        return ''
    try:
        firmware_slot = _read_text(root, 'lib/firmware/android-firmware-slot', 16)
    except MetadataError as error:
        issues.append(str(error))
        return ''
    return firmware_slot if firmware_slot in ('a', 'b') else ''


def _safe_initialized(root: Path, issues: list[str]) -> bool:
    try:
        path, info = _lstat_path(root, 'opt/e5/nv')
    except MetadataError as error:
        issues.append(str(error))
        return False
    return path is not None and info is not None and stat.S_ISDIR(info.st_mode)


def _safe_last_sync(root: Path, issues: list[str]) -> dict:
    try:
        data = _read_json(root, 'etc/e5-nv/last-sync.json', 16384)
    except MetadataError as error:
        issues.append(str(error))
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    direction = data.get('direction')
    if direction in ('from-original', 'to-original'):
        result['direction'] = direction
    timestamp = data.get('time')
    if type(timestamp) is int and timestamp >= 0:
        result['time'] = timestamp
    for key in ('ok', 'reboot_required', 'recovered'):
        value = data.get(key)
        if type(value) is bool:
            result[key] = value
    error = data.get('error')
    if isinstance(error, str) and ERROR_PATTERN.fullmatch(error):
        result['error'] = error
    if result.get('reboot_required') is True:
        stored_boot_id = data.get('boot_id')
        if (
            isinstance(stored_boot_id, str)
            and BOOT_ID_PATTERN.fullmatch(stored_boot_id)
        ):
            try:
                current_boot_id = _read_text(
                    root, 'proc/sys/kernel/random/boot_id', 64,
                )
            except MetadataError as metadata_error:
                issues.append(str(metadata_error))
            else:
                if current_boot_id and current_boot_id != stored_boot_id:
                    result['reboot_required'] = False
    return result


def _safe_job(root: Path, issues: list[str]) -> dict:
    try:
        data = _read_json(root, 'run/e5-nv/job.json', MAX_METADATA_BYTES)
    except MetadataError as error:
        issues.append(str(error))
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    state = data.get('state')
    if state in KNOWN_STATES:
        result['state'] = state
    operation = data.get('operation')
    if operation in METHODS:
        result['operation'] = operation
    phase = data.get('phase')
    if phase in KNOWN_PHASES:
        result['phase'] = phase
    ident = data.get('id')
    if isinstance(ident, str) and JOB_ID_PATTERN.fullmatch(ident):
        result['id'] = ident
    error = data.get('error')
    if isinstance(error, str) and ERROR_PATTERN.fullmatch(error):
        result['error'] = error
    return result


def status(root: Path | str = Path('/')) -> dict:
    root = Path(root)
    issues: list[str] = []
    profile = _safe_profile(root, issues)
    firmware_slot = _safe_firmware_slot(root, issues)
    initialized = _safe_initialized(root, issues)
    last_sync = _safe_last_sync(root, issues)
    job = _safe_job(root, issues)
    reason = issues[0] if issues else READ_ONLY_ERROR
    return {
        'ok': True,
        'read_only': True,
        'busy': job.get('state') in ('queued', 'running'),
        'initialized': initialized,
        'validated': False,
        'work_validated': False,
        'original_validated': False,
        'profile': profile,
        'firmware_slot': firmware_slot,
        'same': False,
        'conflict': False,
        'can_import': False,
        'import_reason': reason,
        'can_export': False,
        'export_reason': reason,
        'reason': reason,
        'last_sync': last_sync,
        'job': job,
    }


def dispatch(method: str, data: dict, root: Path | str = Path('/')) -> dict:
    del data
    if method == 'status':
        return status(root)
    if method in DISABLED_METHODS:
        return {'ok': False, 'error': READ_ONLY_ERROR}
    return {'ok': False, 'error': 'nv_invalid_method'}


def main(
    argv: list[str] | None = None,
    stdin=None,
    root: Path | str | None = None,
) -> int:
    argv = list(sys.argv if argv is None else argv)
    stream = sys.stdin if stdin is None else stdin
    if root is None:
        root = Path(os.environ.get('NX302J_NV_ROOT') or '/')
    if argv[1:] == ['list']:
        print(json.dumps(METHODS))
        return 0
    if len(argv) == 3 and argv[1] == 'call':
        try:
            raw = stream.read(REQUEST_LIMIT + 1)
            if len(raw) > REQUEST_LIMIT:
                raise ValueError('nv_invalid_request')
            data = json.loads(raw or '{}')
            if not isinstance(data, dict):
                raise ValueError('nv_invalid_request')
            print(json.dumps(dispatch(argv[2], data, root)))
        except ValueError as error:
            code = str(error) if str(error).startswith('nv_') else 'nv_operation_failed'
            print(json.dumps({'ok': False, 'error': code}))
        except BlockingIOError:
            print(json.dumps({'ok': False, 'error': 'nv_busy'}))
        except Exception:
            print(json.dumps({'ok': False, 'error': 'nv_operation_failed'}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
