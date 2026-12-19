#!/usr/bin/env python3
"""Stage the NX302J USB role RPC compatibility increment.

The generator targets an offline OpenWrt root. It validates the NX302J board
profile and an exact known NX302J mu300dash source, installs the read-only
ucode schema adapter and guarded role contract, and makes only the minimal RPC
wrapper changes:

* usb_get obtains the existing device-usb state and passes it through the
  ucode adapter, which returns the e5-linux e12e6b0 schema plus legacy aliases
  and advertises role capabilities only from a validated writable NX302J
  Type-C or DWC3 role node.
* usb_set accepts both the upstream e5 kind=lan and the NX302J kind=lan-auto,
  mapping both to the existing device-usb set-lan-auto command.
* usb_set kind=role is routed through the ucode role contract, which rejects
  dangerous values, reads the control value after writing, and restores the
  previous value if the write or readback fails.

The generator migrates known V1 and V2 compatibility markers to V3 while
preserving strict baseline hash validation and atomic file replacement. All
other methods, configuration files and user state remain untouched.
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


PROFILE = 'nx302j'
PROFILE_PATH = Path('etc/e5/device-profile')
DASH_PATH = Path('usr/libexec/rpcd/mu300dash')
HELPER_PATH = Path('usr/libexec/unisoc-modem/usb-compat.uc')
HELPER_MODE = 0o644

LEGACY_MARKER = '# NX302J_USB_COMPAT_V1'
PREVIOUS_MARKER = '# NX302J_USB_COMPAT_V2'
MARKER = '# NX302J_USB_COMPAT_V3'
TEMPLATE_MARKER = 'NX302J_USB_COMPAT_V3'

# Known LF-normalized helpers: previously staged V1 and V2 adapters.
KNOWN_LEGACY_HELPER_SHA256 = {
    'f721864dc72b47cc1d376d459ff3b5033b035d6c9b56b025079e924ede07edb8':
        'nx302j-usb-compat-v1',
    'f795843df04d3c6f3ca9f4c03b065a71f008c28282813d2576e0ee42083bf196':
        'nx302j-usb-compat-v2',
}

# Known LF-normalized sources:
#   a758... raw mu300-linux 981ae59a
#   db39... raw plus dash-compat V1
#   63ae... c13 Wi-Fi sleep increment before the SMS card patch
#   d52d... c13 deployed management mu300dash
KNOWN_BASE_SHA256 = {
    'a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c':
        'mu300-linux-981ae59a',
    '24780e9995c529326a34b6c2d05778188a08324b32de5b5f92fb1553191fd9f1':
        'mu300-linux-dash-compat-v2',
    '63ae0a69a86a7da94680383978ef7162c60bc6069b41c7210f59ef30f6cff778':
        'nx302j-c13-wifi-sleep',
    'd52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60':
        'nx302j-c13-management',
}

E5_SOURCE_HASHES = {
    '9778248bea74dca1f7c0b99556c8d7e844f1db77ada4918d70ed039a7df63780',
    '9affa64fdcbf577cfd7c4c4d9947d3517cf8af9a612995da33743dc63e574139',
}

RUN_M_AND_CASE = """    printf '%s\\n' "$out"
}

case "${1:-}" in
"""

LEGACY_USB_GET_FUNCTION = """# NX302J_USB_COMPAT_V1: adapt usb_get to the e5 schema without role changes.
m_usb_get() {
    local raw result helper ucode_bin
    raw=$("$DASH/device-usb" get 2>/dev/null)
    helper=${MU300_USB_COMPAT_HELPER:-$DASH/usb-compat.uc}
    ucode_bin=${MU300_USB_UCODE:-ucode}
    result=$(printf '%s' "$raw" | "$ucode_bin" "$helper" 2>/dev/null)
    case $result in
        "{"*) printf '%s\\n' "$result" ;;
        *)    printf '%s\\n' "$raw" ;;
    esac
}

"""

LEGACY_RUN_M_WITH_HELPER = (
    RUN_M_AND_CASE.replace(
        'case "${1:-}" in\n',
        LEGACY_USB_GET_FUNCTION + 'case "${1:-}" in\n',
        1,
    )
)

PREVIOUS_USB_GET_FUNCTION = """# NX302J_USB_COMPAT_V2: adapt usb_get and guard NX302J USB role writes.
m_usb_get() {
    local raw result helper ucode_bin
    raw=$("$DASH/device-usb" get 2>/dev/null)
    helper=${MU300_USB_COMPAT_HELPER:-$DASH/usb-compat.uc}
    ucode_bin=${MU300_USB_UCODE:-ucode}
    result=$(printf '%s' "$raw" | "$ucode_bin" "$helper" 2>/dev/null)
    case $result in
        "{"*) printf '%s\\n' "$result" ;;
        *)    printf '%s\\n' "$raw" ;;
    esac
}

m_usb_set_role() {
    local value auto role_control
    value=${1:-}
    auto=${2:-}
    role_control=${MU300_USB_ROLE_FILE:-/sys/class/usb_role/25100000.dwc3-role-switch/role}
    case "$value" in
        device) ;;
        auto|host)
            printf '{"ok":0,"error":"USB role control is unavailable"}\\n'
            return 0
            ;;
        *)
            printf '{"ok":0,"error":"Invalid USB role"}\\n'
            return 0
            ;;
    esac
    case "$auto" in
        0) ;;
        *)
            printf '{"ok":0,"error":"Invalid boot-auto value"}\\n'
            return 0
            ;;
    esac
    if [ ! -e "$role_control" ] || [ ! -w "$role_control" ]; then
        printf '{"ok":0,"error":"USB role control is unavailable"}\\n'
        return 0
    fi
    run_m usb_set:role '"$DASH/device-usb" set-role device 0'
}

"""

PREVIOUS_RUN_M_WITH_HELPER = (
    RUN_M_AND_CASE.replace(
        'case "${1:-}" in\n',
        PREVIOUS_USB_GET_FUNCTION + 'case "${1:-}" in\n',
        1,
    )
)

USB_GET_FUNCTION = """# NX302J_USB_COMPAT_V3: adapt usb_get and enforce the NX302J USB role contract.
m_usb_get() {
    local raw result helper ucode_bin
    raw=$("$DASH/device-usb" get 2>/dev/null)
    helper=${MU300_USB_COMPAT_HELPER:-$DASH/usb-compat.uc}
    ucode_bin=${MU300_USB_UCODE:-ucode}
    result=$(printf '%s' "$raw" | "$ucode_bin" "$helper" 2>/dev/null)
    case $result in
        "{"*) printf '%s\\n' "$result" ;;
        *)    printf '%s\\n' "$raw" ;;
    esac
}

m_usb_set_role() {
    local value auto helper ucode_bin result
    value=${1:-}
    auto=${2:-}
    [ "$#" -eq 2 ] || {
        printf '{"ok":0,"error":"Invalid USB role request"}\\n'
        return 0
    }
    case "$value" in
        auto|device|host) ;;
        *)
            printf '{"ok":0,"error":"Invalid USB role"}\\n'
            return 0
            ;;
    esac
    case "$auto" in
        0) ;;
        1)
            printf '{"ok":0,"error":"Invalid boot-auto value: boot-time USB role is disabled to preserve USB NCM SSH"}\\n'
            return 0
            ;;
        *)
            printf '{"ok":0,"error":"Invalid boot-auto value"}\\n'
            return 0
            ;;
    esac
    helper=${MU300_USB_COMPAT_HELPER:-$DASH/usb-compat.uc}
    ucode_bin=${MU300_USB_UCODE:-ucode}
    result=$("$ucode_bin" "$helper" set-role "$value" "$auto" 2>/dev/null)
    case $result in
        "{"*) printf '%s\\n' "$result" ;;
        *)    printf '{"ok":0,"error":"USB role helper unavailable"}\\n' ;;
    esac
}

"""

RUN_M_WITH_HELPER = (
    RUN_M_AND_CASE.replace(
        'case "${1:-}" in\n',
        USB_GET_FUNCTION + 'case "${1:-}" in\n',
        1,
    )
)

OLD_USB_GET = """        usb_get)    run_m usb_get    '"$DASH/device-usb" get' ;;
"""
NEW_USB_GET = """        usb_get)    run_m usb_get    'm_usb_get' ;;
"""

OLD_LAN_AUTO = """                lan-auto) run_m usb_set:lan-auto '"$DASH/device-usb" set-lan-auto "$value"' ;;
"""
NEW_LAN_AUTO = """                lan|lan-auto) run_m usb_set:lan-auto '"$DASH/device-usb" set-lan-auto "$value"' ;;
"""

OLD_ROLE = """                role) run_m usb_set:role '"$DASH/device-usb" set-role "$value" "$auto"' ;;
"""
NEW_ROLE = """                role) m_usb_set_role "$value" "$auto" ;;
"""


class GenerationError(ValueError):
    """The target root or mu300dash is not a supported NX302J input."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise GenerationError(
            f'expected one {label} anchor, found {count}'
        )
    return text.replace(old, new, 1)


def _template_bytes() -> bytes:
    template = Path(__file__).with_name('usb-compat.uc')
    if template.is_symlink() or not template.is_file():
        raise GenerationError('missing usb-compat.uc template')
    raw = template.read_bytes()
    try:
        text = raw.decode('utf-8').replace('\r\n', '\n')
    except UnicodeDecodeError as error:
        raise GenerationError('usb-compat.uc template is not UTF-8') from error
    if text.count(TEMPLATE_MARKER) != 1:
        raise GenerationError('usb-compat.uc template marker mismatch')
    if not text.endswith('\n'):
        text += '\n'
    return text.encode('utf-8')


def _decode_script(raw: bytes, label: str) -> str:
    if not raw or b'\x00' in raw:
        raise GenerationError(f'{label} is empty or contains NUL bytes')
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as error:
        raise GenerationError(f'{label} is not UTF-8') from error
    return text.replace('\r\n', '\n')


def _reverse_v1(text: str) -> str:
    text = _replace_once(text, LEGACY_RUN_M_WITH_HELPER, RUN_M_AND_CASE,
                         'legacy usb_get helper')
    text = _replace_once(text, NEW_USB_GET, OLD_USB_GET,
                         'legacy usb_get dispatch')
    text = _replace_once(text, NEW_LAN_AUTO, OLD_LAN_AUTO,
                         'legacy usb_set LAN dispatch')
    return text


def _reverse_v2(text: str) -> str:
    text = _replace_once(text, PREVIOUS_RUN_M_WITH_HELPER, RUN_M_AND_CASE,
                         'installed usb_get helper')
    text = _replace_once(text, NEW_USB_GET, OLD_USB_GET,
                         'installed usb_get dispatch')
    text = _replace_once(text, NEW_LAN_AUTO, OLD_LAN_AUTO,
                         'installed usb_set LAN dispatch')
    text = _replace_once(text, NEW_ROLE, OLD_ROLE,
                         'installed usb_set role dispatch')
    return text


def _reverse_v3(text: str) -> str:
    text = _replace_once(text, RUN_M_WITH_HELPER, RUN_M_AND_CASE,
                         'installed V3 usb_get helper')
    text = _replace_once(text, NEW_USB_GET, OLD_USB_GET,
                         'installed V3 usb_get dispatch')
    text = _replace_once(text, NEW_LAN_AUTO, OLD_LAN_AUTO,
                         'installed V3 usb_set LAN dispatch')
    text = _replace_once(text, NEW_ROLE, OLD_ROLE,
                         'installed V3 usb_set role dispatch')
    return text


def _base_preimage(text: str) -> str:
    v3_count = text.count(MARKER)
    v2_count = text.count(PREVIOUS_MARKER)
    v1_count = text.count(LEGACY_MARKER)
    if v3_count + v2_count + v1_count != 1:
        raise GenerationError('expected exactly one NX302J USB compatibility marker')
    if v3_count == 1:
        return _reverse_v3(text)
    if v2_count == 1:
        return _reverse_v2(text)
    return _reverse_v1(text)


def _apply_v3(text: str) -> str:
    text = _replace_once(text, RUN_M_AND_CASE, RUN_M_WITH_HELPER,
                         'run_m and dispatch boundary')
    text = _replace_once(text, OLD_USB_GET, NEW_USB_GET, 'usb_get dispatch')
    text = _replace_once(text, OLD_LAN_AUTO, NEW_LAN_AUTO, 'usb_set LAN dispatch')
    text = _replace_once(text, OLD_ROLE, NEW_ROLE, 'usb_set role dispatch')
    return text


def inspect_script(raw: bytes, source: str = '<memory>') -> dict:
    """Validate a mu300dash source and return its compatibility state."""
    text = _decode_script(raw, source)
    normalized_sha = _sha256(text.encode('utf-8'))
    legacy_count = text.count(LEGACY_MARKER)
    previous_count = text.count(PREVIOUS_MARKER)
    marker_count = text.count(MARKER)
    known_markers = legacy_count + previous_count + marker_count

    if known_markers:
        if legacy_count > 1 or previous_count > 1 or marker_count > 1:
            raise GenerationError('duplicate NX302J USB compatibility marker')
        if known_markers > 1:
            raise GenerationError('conflicting NX302J USB compatibility markers')
        preimage = _base_preimage(text)
        preimage_sha = _sha256(preimage.encode('utf-8'))
        if preimage_sha not in KNOWN_BASE_SHA256:
            raise GenerationError(
                'NX302J USB compatibility marker is present but the source '
                f'preimage is unknown ({preimage_sha})'
            )
        current = marker_count == 1
        return {
            'state': 'patched' if current else 'patchable',
            'legacy': not current,
            'legacy_version': (
                3 if current else 2 if previous_count else 1
            ),
            'sha256': _sha256(raw),
            'normalized_sha256': normalized_sha,
            'base': KNOWN_BASE_SHA256[preimage_sha],
        }

    if normalized_sha in E5_SOURCE_HASHES or 't551m-sms' in text:
        raise GenerationError(
            'refusing e5-linux/changxing60 mu300dash; it is a different backend'
        )
    if normalized_sha not in KNOWN_BASE_SHA256:
        raise GenerationError(
            'unknown mu300dash source sha256: ' + normalized_sha
        )
    base_name = KNOWN_BASE_SHA256[normalized_sha]

    _apply_v3(text)
    return {
        'state': 'patchable',
        'legacy': False,
        'sha256': _sha256(raw),
        'normalized_sha256': normalized_sha,
        'base': base_name,
    }


def patch_script(raw: bytes, source: str = '<memory>') -> tuple[bytes, dict]:
    """Return LF-normalized patched mu300dash bytes and its inspection."""
    before = inspect_script(raw, source=source)
    text = _decode_script(raw, source)
    if before['state'] == 'patchable':
        if before.get('legacy'):
            text = _base_preimage(text)
        text = _apply_v3(text)
    if not text.endswith('\n'):
        text += '\n'
    data = text.encode('utf-8')
    after = inspect_script(data, source=source)
    if after['state'] != 'patched':
        raise GenerationError('generated mu300dash did not verify as patched')
    return data, after


def _resolve_root(root: Path) -> Path:
    candidate = Path(root)
    if not candidate.is_dir():
        raise GenerationError('target root is not a directory')
    resolved = candidate.resolve()
    if resolved == Path(resolved.anchor):
        raise GenerationError('refusing the host filesystem root')
    return resolved


def _target(root: Path, relative: Path, *, output: bool) -> Path:
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise GenerationError('unsafe target path: ' + str(relative))
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink():
            raise GenerationError('refusing symlink target: ' + str(relative))
        last = index == len(relative.parts) - 1
        if not last:
            if current.exists() and not current.is_dir():
                raise GenerationError(
                    'target parent is not a directory: ' + str(relative)
                )
            if not output and not current.exists():
                break
        elif current.exists() and not current.is_file():
            raise GenerationError(
                'target is not a regular file: ' + str(relative)
            )
    return root.joinpath(*relative.parts)


def _read_input(root: Path, relative: Path) -> bytes:
    path = _target(root, relative, output=False)
    if not path.is_file():
        raise GenerationError('missing target file: ' + str(relative))
    try:
        return path.read_bytes()
    except OSError as error:
        raise GenerationError(
            f'cannot read target file {relative}: {error}'
        ) from error


def _plan(root: Path) -> tuple[tuple[Path, bytes, int], ...]:
    root = _resolve_root(root)
    profile_path = _target(root, PROFILE_PATH, output=False)
    if not profile_path.is_file():
        raise GenerationError('missing NX302J device profile')
    try:
        profile = profile_path.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError) as error:
        raise GenerationError('cannot read NX302J device profile') from error
    if profile != PROFILE:
        raise GenerationError(
            f'device profile is {profile or "<empty>"}, expected {PROFILE}'
        )

    dash = _target(root, DASH_PATH, output=False)
    if not dash.is_file():
        raise GenerationError('missing mu300dash target')
    raw_dash = _read_input(root, DASH_PATH)
    raw_dash_stat = dash.stat()
    dash_mode = stat.S_IMODE(raw_dash_stat.st_mode) or 0o755
    patched_dash, inspection = patch_script(raw_dash, source=str(dash))

    helper = _target(root, HELPER_PATH, output=True)
    helper_data = _template_bytes()
    changes: list[tuple[Path, bytes, int]] = []

    if raw_dash.replace(b'\r\n', b'\n') != patched_dash:
        changes.append((dash, patched_dash, dash_mode))
    elif inspection['state'] != 'patched':
        raise GenerationError('mu300dash patch state disappeared')

    if helper.exists():
        current = helper.read_bytes()
        normalized_current = current.replace(b'\r\n', b'\n')
        if current != helper_data:
            if normalized_current == helper_data:
                changes.append((helper, helper_data, HELPER_MODE))
            elif _sha256(normalized_current) in KNOWN_LEGACY_HELPER_SHA256:
                changes.append((helper, helper_data, HELPER_MODE))
            else:
                raise GenerationError(
                    'refusing to overwrite unexpected existing usb-compat.uc'
                )
        elif os.name != 'nt' and stat.S_IMODE(helper.stat().st_mode) != HELPER_MODE:
            changes.append((helper, helper_data, HELPER_MODE))
    else:
        changes.append((helper, helper_data, HELPER_MODE))

    return tuple(changes)


def check(root: Path) -> tuple[str, ...]:
    """Return managed paths that would change; performs no writes."""
    return tuple(str(path) for path, _data, _mode in _plan(root))


def _write_atomic(path: Path, data: bytes, mode: int) -> None:
    if path.is_symlink():
        raise GenerationError('refusing to replace output symlink: ' + str(path))
    if path.exists() and not path.is_file():
        raise GenerationError('output is not a regular file: ' + str(path))
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.',
        suffix='.usb-compat.tmp',
        dir=str(path.parent),
    )
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != 'nt':
            os.chmod(temporary, mode)
        os.replace(temporary, path)
        if os.name != 'nt':
            os.chmod(path, mode)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def stage(root: Path) -> tuple[str, ...]:
    """Apply the compatibility increment to an offline NX302J root."""
    changes = _plan(root)
    for path, data, mode in changes:
        _write_atomic(path, data, mode)
    return tuple(str(path) for path, _data, _mode in changes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--root',
        required=True,
        type=Path,
        help='offline NX302J OpenWrt root',
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='verify the managed files without writing',
    )
    args = parser.parse_args(argv)
    try:
        if args.check:
            pending = check(args.root)
            report = {
                'ok': not pending,
                'mode': 'check',
                'pending': list(pending),
            }
            print(json.dumps(report, ensure_ascii=False))
            return 0 if not pending else 2
        changed = stage(args.root)
        root = _resolve_root(args.root)
        report = {
            'ok': True,
            'mode': 'stage',
            'changed': list(changed),
            'helper_sha256': _sha256((root / HELPER_PATH).read_bytes()),
            'mu300dash_sha256': _sha256(
                (root / DASH_PATH).read_bytes().replace(b'\r\n', b'\n')
            ),
        }
        print(json.dumps(report, ensure_ascii=False))
        return 0
    except (OSError, UnicodeError, GenerationError) as error:
        print('usb-compat generate: ' + str(error), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
