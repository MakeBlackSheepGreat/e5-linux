#!/usr/bin/env python3
"""Stage the NX302J screen USB role contract into an offline OpenWrt root."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


PROFILE = 'nx302j'
PROFILE_PATH = Path('etc/e5/device-profile')
BASE_PATH = Path('usr/libexec/unisoc-modem/device-usb.nx302j-base')
DEVICE_PATH = Path('usr/libexec/unisoc-modem/device-usb')
HELPER_PATH = Path('usr/libexec/unisoc-modem/screen-usb-role')
DASH_PATH = Path('usr/libexec/rpcd/mu300dash')
SCREEN_PATH = Path('usr/share/e5-infoscreen/settings.uc')

WRAPPER_MARKER = 'NX302J_SCREEN_USB_ROLE_WRAPPER_V1'
HELPER_MARKER = 'NX302J_SCREEN_USB_ROLE_V1'
DASH_MARKER = 'NX302J_SCREEN_USB_ROLE_MU300DASH_V1'
SCREEN_MARKER = 'NX302J_SCREEN_USB_ROLE_SETTINGS_V1'

KNOWN_DEVICE_USB = {
    '8e8387715466f49e52352e8d9c417836d997574a94836649d8e61a3a2849b8e8':
        'nx302j-deployed-mu300-shell',
    'b227f60d44982029510db9868a0ce558b58a6535f0ccfec30f53a180e3178b75':
        'e5-t551m-python',
}

OLD_DASH_FUNCS = '''m_usb_get() {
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
'''

NEW_DASH_FUNCS = f'''# {DASH_MARKER}: the wrapper owns capability, persistence and rollback.
m_usb_get() {{
    "$DASH/device-usb" get
}}

m_usb_set_role() {{
    "$DASH/device-usb" set-role "$@"
}}
'''

OLD_SCREEN_ITEM = '''\t\t\t{ id:'usb_host_boot', type:'toggle', label:L('开机启用主机模式','Start in host mode'), value:!!s.role_auto, confirm:true, reload:true,
\t\t\t  note:L('开启会切到主机策略；关闭恢复自动识别','Enabling selects host mode; disabling restores automatic detection') },'''

NEW_SCREEN_ITEM = f'''\t\t\t// {SCREEN_MARKER}
\t\t\t{{ id:'usb_host_boot',
\t\t\t  type:(s.host_supported && s.usb_host_boot_supported) ? 'toggle' : 'info',
\t\t\t  label:L('开机启用主机模式','Start in host mode'),
\t\t\t  value:(s.host_supported && s.usb_host_boot_supported) ? !!s.role_auto : L('不可用','Unavailable'),
\t\t\t  confirm:true, reload:true,
\t\t\t  note:(s.host_supported && s.usb_host_boot_supported)
\t\t\t    ? L('开启会切到主机策略；关闭恢复自动识别','Enabling selects host mode; disabling restores automatic detection')
\t\t\t    : L('当前板级未同时提供主机控制和持久化启动接口','Host control and persistent boot intent are unavailable') }},'''


class GenerationError(ValueError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalized(data: bytes) -> bytes:
    return data.replace(b'\r\n', b'\n')


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise GenerationError(f'expected one {label} anchor, found {count}')
    return text.replace(old, new, 1)


def target(root: Path, relative: Path, *, output: bool = False) -> Path:
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise GenerationError('unsafe target path')
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink():
            raise GenerationError(f'refusing symlink target: {relative}')
        if not output and not current.exists():
            break
    return root / relative


def template(name: str) -> bytes:
    path = Path(__file__).with_name(name)
    if path.is_symlink() or not path.is_file():
        raise GenerationError(f'missing template {name}')
    raw = path.read_bytes()
    try:
        text = normalized(raw).decode('utf-8')
    except UnicodeDecodeError as error:
        raise GenerationError(f'{name} is not UTF-8') from error
    marker = HELPER_MARKER if name == 'screen-usb-role' else WRAPPER_MARKER
    if text.count(marker) != 1:
        raise GenerationError(f'{name} marker mismatch')
    if not text.endswith('\n'):
        text += '\n'
    return text.encode('utf-8')


def patch_dash(raw: bytes) -> bytes:
    try:
        text = normalized(raw).decode('utf-8')
    except UnicodeDecodeError as error:
        raise GenerationError('mu300dash is not UTF-8') from error
    if DASH_MARKER in text:
        if text.count(DASH_MARKER) != 1:
            raise GenerationError('duplicate mu300dash marker')
        return text.encode('utf-8')
    if '# NX302J_USB_COMPAT_V3' not in text:
        raise GenerationError('mu300dash must contain the existing USB V3 increment')
    text = replace_once(text, OLD_DASH_FUNCS, NEW_DASH_FUNCS, 'USB V3 helper functions')
    return text.encode('utf-8')


def patch_screen(raw: bytes) -> bytes:
    try:
        text = normalized(raw).decode('utf-8')
    except UnicodeDecodeError as error:
        raise GenerationError('screen settings.uc is not UTF-8') from error
    if SCREEN_MARKER in text:
        if text.count(SCREEN_MARKER) != 1:
            raise GenerationError('duplicate screen marker')
        return text.encode('utf-8')
    text = replace_once(text, OLD_SCREEN_ITEM, NEW_SCREEN_ITEM, 'USB host boot item')
    return text.encode('utf-8')


def plan(root: Path) -> list[tuple[Path, bytes, int]]:
    if not root.is_dir():
        raise GenerationError('target root is not a directory')
    root = root.resolve()
    if root == Path(root.anchor):
        raise GenerationError('refusing host filesystem root')
    profile = target(root, PROFILE_PATH)
    if not profile.is_file() or profile.read_text(encoding='utf-8').strip() != PROFILE:
        raise GenerationError('target is not an nx302j OpenWrt root')

    device = target(root, DEVICE_PATH)
    base = target(root, BASE_PATH, output=True)
    if not device.exists() and not base.exists():
        raise GenerationError('missing device-usb backend')
    if base.exists():
        base_raw = base.read_bytes()
        if sha256(normalized(base_raw)) not in KNOWN_DEVICE_USB:
            raise GenerationError('unknown saved device-usb baseline')
        base_mode = stat.S_IMODE(base.stat().st_mode) or 0o755
    else:
        base_raw = device.read_bytes()
        base_mode = stat.S_IMODE(device.stat().st_mode) or 0o755
        if sha256(normalized(base_raw)) not in KNOWN_DEVICE_USB:
            raise GenerationError(
                'unknown device-usb source sha256: ' + sha256(normalized(base_raw))
            )

    wrapper = template('device-usb-wrapper.sh')
    helper = template('screen-usb-role')
    dash = target(root, DASH_PATH)
    screen = target(root, SCREEN_PATH)
    if not dash.is_file():
        raise GenerationError('missing mu300dash')
    if not screen.is_file():
        raise GenerationError('missing shared information-screen settings.uc')
    dash_data = patch_dash(dash.read_bytes())
    screen_data = patch_screen(screen.read_bytes())

    changes: list[tuple[Path, bytes, int]] = []
    if not base.exists():
        changes.append((base, base_raw, base_mode))
    if not device.is_file() or device.read_bytes().replace(b'\r\n', b'\n') != wrapper:
        changes.append((device, wrapper, 0o755))
    helper_path = target(root, HELPER_PATH, output=True)
    if not helper_path.is_file() or helper_path.read_bytes().replace(b'\r\n', b'\n') != helper:
        changes.append((helper_path, helper, 0o755))
    if dash.read_bytes().replace(b'\r\n', b'\n') != dash_data:
        changes.append((dash, dash_data, stat.S_IMODE(dash.stat().st_mode) or 0o755))
    if screen.read_bytes().replace(b'\r\n', b'\n') != screen_data:
        changes.append((screen, screen_data, stat.S_IMODE(screen.stat().st_mode) or 0o644))
    return changes


def atomic_write(path: Path, data: bytes, mode: int) -> None:
    if path.is_symlink():
        raise GenerationError('refusing output symlink')
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.', suffix='.tmp', dir=str(path.parent)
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


def check(root: Path) -> tuple[str, ...]:
    return tuple(str(path) for path, _data, _mode in plan(root))


def stage(root: Path) -> tuple[str, ...]:
    root = root.resolve()
    changes = plan(root)
    for path, data, mode in changes:
        atomic_write(path, data, mode)
    return tuple(str(path) for path, _data, _mode in changes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.check:
            pending = check(args.root)
            print(json.dumps({'ok': not pending, 'pending': list(pending)}))
            return 0 if not pending else 2
        changed = stage(args.root)
        print(json.dumps({'ok': True, 'changed': list(changed)}))
        return 0
    except (OSError, UnicodeError, GenerationError) as error:
        print(f'screen-usb-role generate: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
