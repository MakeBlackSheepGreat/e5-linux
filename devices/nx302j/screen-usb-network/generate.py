#!/usr/bin/env python3
"""Stage the NX302J screen USB network contract into an offline root."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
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
PROFILE_PATH = Path('etc/e5/device-profile')
BASE_PATH = Path('usr/libexec/unisoc-modem/device-usb.nx302j-network-base')
DEVICE_PATH = Path('usr/libexec/unisoc-modem/device-usb')
HELPER_PATH = Path('usr/libexec/unisoc-modem/screen-usb-network')
SCREEN_PATH = Path('usr/share/e5-infoscreen/settings.uc')

WRAPPER_MARKER = 'NX302J_SCREEN_USB_NETWORK_WRAPPER_V1'
HELPER_MARKER = 'NX302J_SCREEN_USB_NETWORK_V1'
SCREEN_MARKER = 'NX302J_SCREEN_USB_NETWORK_UI_V1'

# Existing NX302J live backend, the shared upstream candidates, and the
# already-staged screen-usb-role wrapper are the only accepted base sources.
KNOWN_BASE_SHA256 = {
    '8e8387715466f49e52352e8d9c417836d997574a94836649d8e61a3a2849b8e8':
        'nx302j-live-mu300-shell',
    'b227f60d44982029510db9868a0ce558b58a6535f0ccfec30f53a180e3178b75':
        'e5-t551m-python',
    'bf1ec78e283efa2f7ae6b37fa0e396e750086c91e766a90f230ff368aed2564c':
        'workspace-t551m-python',
    'c2a51781919c7b8329d9b1f6b50391dc445e8a4c1a0e5c8a4ad682cdc9f4687c':
        'screen-usb-role-wrapper-v1',
}

OLD_USB_UI = '''\t\t\t{ id:'usb_net_current', type:'info', label:L('当前共享协议','Current sharing protocol'), value:uc(s.net_current || 'ncm'),
\t\t\t  note:s.net_boot?.error || L('主机模式下不使用共享协议','Sharing protocol is unused in host mode') },
\t\t\t{ id:'usb_net_mode', type:s.net_available ? 'choice' : 'info', label:L('USB 共享协议','USB sharing protocol'), value:s.net_mode ?? 'ncm', reload:true,
\t\t\t  options:map(s.net_supported ?? ['ncm'], value=>({value,label:uc(value)})),
\t\t\t  note:L('下次重启生效；ECM 主要用于 Linux/macOS','Applies at next boot; ECM is mainly for Linux/macOS') },
\t\t\t{ id:'usb_net_scope', type:'choice', label:L('生效期限','Apply for'), value:s.net_scope ?? 'permanent', reload:true,
\t\t\t  options:[{value:'permanent',label:L('永久','Every boot')},{value:'once',label:L('仅下次重启','Next boot only')}] },
\t\t\t{ id:'usb_net_auto', type:'toggle', label:L('启用所选协议','Use selected protocol'), value:!!s.net_auto, reload:true,
\t\t\t  note:L('关闭后下次启动使用默认 NCM','When off, the next boot uses NCM') },
\t\t\t{ id:'usb_lan_auto', type:'toggle', label:L('USB 网卡自动加入 LAN','Add USB Ethernet to LAN'), value:!!s.lan_auto, reload:true },'''

UI_HELPERS = f'''/* {SCREEN_MARKER}: use the screen-usb-network contract metadata. */
function nxUsbNetworkField(s, id) {{
\tlet c = s?.usb_network_contract?.fields?.[id];
\treturn (c != null && type(c) == 'object') ? c : {{ access:'unavailable', diagnostic:'usb_network_contract_missing' }};
}}
function nxUsbNetworkAccess(s, id) {{
\treturn nxUsbNetworkField(s, id).access ?? 'unavailable';
}}

'''

NEW_USB_UI = '''\t\t\t{ id:'usb_net_current', type:'info', label:L('当前共享协议','Current sharing protocol'), value:uc(s.net_current || 'ncm'),
\t\t\t  note:s.net_boot?.error || s.usb_network_contract?.diagnostic || L('主机模式下不使用共享协议','Sharing protocol is unused in host mode') },
\t\t\t{ id:'usb_net_mode',
\t\t\t  type:nxUsbNetworkAccess(s, 'usb_net_mode') == 'writable' ? 'choice' : 'info',
\t\t\t  label:L('USB 网络模式选择','USB network mode'),
\t\t\t  value:nxUsbNetworkAccess(s, 'usb_net_mode') == 'unavailable'
\t\t\t    ? L('不可用','Unavailable')
\t\t\t    : uc(s.net_mode ?? 'ncm') + (nxUsbNetworkAccess(s, 'usb_net_mode') == 'readonly' ? L('（只读）',' (read only)') : ''),
\t\t\t  reload:true,
\t\t\t  options:map(s.net_supported ?? ['ncm'], value=>({value,label:uc(value)})),
\t\t\t  note:nxUsbNetworkAccess(s, 'usb_net_mode') == 'writable'
\t\t\t    ? L('下次重启生效；ECM 主要用于 Linux/macOS','Applies at next boot; ECM is mainly for Linux/macOS')
\t\t\t    : (nxUsbNetworkField(s, 'usb_net_mode').diagnostic || L('当前硬件或后端不支持写入','Writing is unavailable on this backend')) },
\t\t\t{ id:'usb_net_scope',
\t\t\t  type:nxUsbNetworkAccess(s, 'usb_net_scope') == 'writable' ? 'choice' : 'info',
\t\t\t  label:L('USB 网络作用范围','USB network scope'),
\t\t\t  value:nxUsbNetworkAccess(s, 'usb_net_scope') == 'unavailable'
\t\t\t    ? L('不可用','Unavailable')
\t\t\t    : ((s.net_scope ?? 'permanent') == 'once' ? L('仅下次重启','Next boot only') : L('永久','Every boot'))
\t\t\t      + (nxUsbNetworkAccess(s, 'usb_net_scope') == 'readonly' ? L('（只读）',' (read only)') : ''),
\t\t\t  reload:true,
\t\t\t  options:[{value:'permanent',label:L('永久','Every boot')},{value:'once',label:L('仅下次重启','Next boot only')}],
\t\t\t  note:nxUsbNetworkAccess(s, 'usb_net_scope') == 'writable'
\t\t\t    ? L('设置下一次网络模式切换的保存期限','Controls how long the next network mode selection persists')
\t\t\t    : (nxUsbNetworkField(s, 'usb_net_scope').diagnostic || L('当前状态下只读','Read only in the current state')) },
\t\t\t{ id:'usb_net_auto',
\t\t\t  type:nxUsbNetworkAccess(s, 'usb_net_auto') == 'writable' ? 'toggle' : 'info',
\t\t\t  label:L('自动网络模式','Automatic network mode'),
\t\t\t  value:nxUsbNetworkAccess(s, 'usb_net_auto') == 'writable'
\t\t\t    ? !!s.net_auto
\t\t\t    : (nxUsbNetworkAccess(s, 'usb_net_auto') == 'unavailable'
\t\t\t      ? L('不可用','Unavailable')
\t\t\t      : (!!s.net_auto ? L('已启用（只读）','Enabled (read only)') : L('已关闭（只读）','Disabled (read only)'))),
\t\t\t  reload:true,
\t\t\t  note:nxUsbNetworkAccess(s, 'usb_net_auto') == 'writable'
\t\t\t    ? L('关闭后下次启动使用默认 NCM','When off, the next boot uses NCM')
\t\t\t    : (nxUsbNetworkField(s, 'usb_net_auto').diagnostic || L('当前状态下只读','Read only in the current state')) },
\t\t\t{ id:'usb_lan_auto',
\t\t\t  type:nxUsbNetworkAccess(s, 'usb_lan_auto') == 'writable' ? 'toggle' : 'info',
\t\t\t  label:L('USB LAN 自动管理','USB LAN automatic management'),
\t\t\t  value:nxUsbNetworkAccess(s, 'usb_lan_auto') == 'writable'
\t\t\t    ? !!s.lan_auto
\t\t\t    : (nxUsbNetworkAccess(s, 'usb_lan_auto') == 'unavailable'
\t\t\t      ? L('不可用','Unavailable')
\t\t\t      : (!!s.lan_auto ? L('已启用（只读）','Enabled (read only)') : L('已关闭（只读）','Disabled (read only)'))),
\t\t\t  reload:true,
\t\t\t  note:nxUsbNetworkAccess(s, 'usb_lan_auto') == 'writable'
\t\t\t    ? L('仅由 device-usb 管理；主机模式下自动加入新 USB 网卡','Owned by device-usb; new USB Ethernet adapters join automatically in host mode')
\t\t\t    : (nxUsbNetworkField(s, 'usb_lan_auto').diagnostic || L('当前状态下只读','Read only in the current state')) },'''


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
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise GenerationError(f'refusing symlink target: {relative}')
        if not output and not current.exists():
            break
    return root / relative


def template(name: str):
    path = Path(__file__).with_name(name)
    if path.is_symlink() or not path.is_file():
        raise GenerationError(f'missing template {name}')
    raw = normalized(path.read_bytes())
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as error:
        raise GenerationError(f'{name} is not UTF-8') from error
    marker = HELPER_MARKER if name == 'screen-usb-network' else WRAPPER_MARKER
    if text.count(marker) != 1:
        raise GenerationError(f'{name} marker mismatch')
    if not text.endswith('\n'):
        text += '\n'
    return text.encode('utf-8')


def patch_screen(raw: bytes) -> bytes:
    try:
        text = normalized(raw).decode('utf-8')
    except UnicodeDecodeError as error:
        raise GenerationError('settings.uc is not UTF-8') from error
    if SCREEN_MARKER in text:
        if text.count(SCREEN_MARKER) != 1:
            raise GenerationError('duplicate screen USB network marker')
        if OLD_USB_UI in text:
            raise GenerationError('partial screen USB network patch')
        return text.encode('utf-8')
    text = replace_once(text, 'const usb_cat = {\n', UI_HELPERS + 'const usb_cat = {\n',
                        'usb card declaration')
    text = replace_once(text, OLD_USB_UI, NEW_USB_UI, 'USB network items')
    return text.encode('utf-8')


def _validate_saved_base(raw: bytes, label: str) -> None:
    digest = sha256(normalized(raw))
    if digest not in KNOWN_BASE_SHA256:
        raise GenerationError(f'unknown {label} sha256: {digest}')


def plan(root: Path):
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
        _validate_saved_base(base_raw, 'saved device-usb network base')
        base_mode = stat.S_IMODE(base.stat().st_mode) or 0o755
        current_raw = device.read_bytes() if device.is_file() else b''
        marker_count = normalized(current_raw).count(WRAPPER_MARKER.encode('ascii'))
        if current_raw and marker_count != 1:
            raise GenerationError('saved network base exists but device-usb is not the network wrapper')
    else:
        current_raw = device.read_bytes()
        _validate_saved_base(current_raw, 'device-usb source')
        base_raw = current_raw
        base_mode = stat.S_IMODE(device.stat().st_mode) or 0o755

    wrapper = template('device-usb-wrapper.sh')
    helper = template('screen-usb-network')
    screen = target(root, SCREEN_PATH)
    if not screen.is_file():
        raise GenerationError('missing shared information-screen settings.uc')
    screen_data = patch_screen(screen.read_bytes())

    changes = []
    if not base.exists():
        changes.append((base, base_raw, base_mode))
    if not device.is_file() or normalized(device.read_bytes()) != wrapper:
        changes.append((device, wrapper, 0o755))
    helper_path = target(root, HELPER_PATH, output=True)
    if not helper_path.is_file() or normalized(helper_path.read_bytes()) != helper:
        changes.append((helper_path, helper, 0o755))
    if normalized(screen.read_bytes()) != normalized(screen_data):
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
        _replace_file(temporary, path)
        if os.name != 'nt':
            os.chmod(path, mode)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def check(root: Path):
    return tuple(str(path) for path, _data, _mode in plan(root))


def stage(root: Path):
    root = root.resolve()
    changes = plan(root)
    for path, data, mode in changes:
        atomic_write(path, data, mode)
    return tuple(str(path) for path, _data, _mode in changes)


def main(argv=None) -> int:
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
        print(f'screen-usb-network generate: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
