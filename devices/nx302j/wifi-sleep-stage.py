#!/usr/bin/env python3
"""Stage the upstream event-driven unisoc-wifi-sleep service for NX302J.

The command-line entry point only updates an existing NX302J offline root. It
does not start services, call ubus, touch a device, or use the network.
"""
from __future__ import annotations

import argparse
import json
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


HERE = Path(__file__).resolve().parent
UP = HERE.parents[1] / 'openwrt/luci-app-t551m'
DASH = 'usr/libexec/rpcd/mu300dash'
DEVICE = 'www/luci-static/resources/view/mu300/device.js'
# Retained as a source-compatibility constant for old callers. New staging
# never installs the deprecated standalone hotspot owner.
HOT = 'opt/nx-e5/nx-hotspot.uc'
PROFILE = 'nx302j'
PROFILE_MARKER = 'etc/e5/device-profile'

WIFI_SLEEP = 'usr/libexec/unisoc-modem/wifi-sleep'
WIFI_SLEEP_POLICY = 'usr/libexec/unisoc-modem/wifi-sleep.uc'
WIFI_SLEEP_INPUT = 'usr/libexec/unisoc-modem/wifi-sleep-input.uc'
WIFI_SLEEP_INIT = 'etc/init.d/unisoc-wifi-sleep'
WIFI_SLEEP_HOTPLUGS = (
    'etc/hotplug.d/power_supply/90-unisoc-wifi-sleep',
    'etc/hotplug.d/extcon/90-unisoc-wifi-sleep',
    'etc/hotplug.d/input/90-unisoc-wifi-sleep',
)
WIFI_SLEEP_DEFAULTS = 'etc/uci-defaults/98-unisoc-wifi-sleep'
WIFI_SLEEP_KEYS = 'usr/share/unisoc-wifi-sleep/keys'
WIFI_SLEEP_CARD = 'www/luci-static/resources/mu300/wifi-sleep.js'
WIFI_SLEEP_ACL = 'usr/share/rpcd/acl.d/luci-app-nx-wifi-sleep.json'

WIFI_SLEEP_GET = '\t"wifi_sleep_get": { },\n'
WIFI_SLEEP_SET = '\t"wifi_sleep_set": { "minutes": "String" },\n'
WIFI_SLEEP_DISPATCH = (
    '        wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;\n'
    '        wifi_sleep_set) ucode "$DASH/wifi-sleep" set "$(inp \'@.minutes\')" ;;\n'
)


def _lf(raw: bytes) -> bytes:
    return raw.replace(b'\r\n', b'\n')


def _upstream(relative: str) -> bytes:
    path = UP / 'root' / relative
    if path.is_symlink() or not path.is_file():
        raise ValueError('Missing upstream Wi-Fi sleep input: ' + relative)
    return _lf(path.read_bytes())


def _upstream_file(relative: str) -> bytes:
    return _upstream(relative)


def _insert_once(text: str, anchor: str, addition: str, label: str) -> str:
    if addition in text:
        return text
    count = text.count(anchor)
    if count != 1:
        raise ValueError('Unrecognized mu300dash Wi-Fi sleep anchor: ' + label)
    return text.replace(anchor, anchor + addition, 1)


def _patch_dash(raw: bytes) -> bytes:
    entry = raw.decode('utf8').replace('\r\n', '\n')
    # Keep the exact upstream forwarding contract. Both declarations and both
    # dispatch cases are required; partial old patches fail closed.
    if 'wifi_sleep_' not in entry:
        entry = _insert_once(
            entry,
            '\t"traffic_import": { "slot": "String", "csv": "String", "mode": "String", "confirm": false },\n',
            WIFI_SLEEP_GET + WIFI_SLEEP_SET,
            'method declarations',
        )
        anchor = (
            '        traffic_export|traffic_import)\n'
        )
        start = entry.find(anchor)
        if start < 0:
            raise ValueError('Unrecognized mu300dash Wi-Fi sleep anchor: traffic dispatch')
        end = entry.find('            ;;\n', start)
        if end < 0:
            raise ValueError('Unrecognized mu300dash Wi-Fi sleep anchor: traffic dispatch end')
        end += len('            ;;\n')
        entry = entry[:end] + WIFI_SLEEP_DISPATCH + entry[end:]
    for token in (
        '\t"wifi_sleep_get": { },\n',
        '\t"wifi_sleep_set": { "minutes": "String" },\n',
        '        wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;\n',
        '        wifi_sleep_set) ucode "$DASH/wifi-sleep" set "$(inp \'@.minutes\')" ;;\n',
    ):
        if entry.count(token) != 1:
            raise ValueError('Incomplete or duplicate Wi-Fi sleep RPC forwarding')
    return entry.encode('utf8')


def _patch_device(raw: bytes) -> bytes:
    view = raw.decode('utf8').replace('\r\n', '\n')
    if 'WifiSleep' in view:
        if 'WifiSleep.mount(root)' not in view:
            raise ValueError('Incomplete Wi-Fi sleep LuCI card wiring')
        return view.encode('utf8')
    view = _insert_once(
        view,
        "'require mu300.network-performance as NetworkPerformance';",
        "\n'require mu300.wifi-sleep as WifiSleep';",
        'device require',
    )
    view = _insert_once(
        view,
        'this._networkPerformance = NetworkPerformance.mount(root);',
        '\n\t\tthis._wifiSleep = WifiSleep.mount(root);',
        'device mount',
    )
    view = _insert_once(
        view,
        'if (this._networkPerformance) this._networkPerformance.dispose();',
        '\n\t\tif (this._wifiSleep) this._wifiSleep.dispose();',
        'device dispose',
    )
    return view.encode('utf8')


def files(dash: bytes, device: bytes, hotspot: bytes | None = None) -> dict[str, tuple[bytes, int]]:
    """Return the NX302J Wi-Fi sleep files.

    ``hotspot`` is accepted only for old callers and is ignored. The old
    standalone hotspot owner is intentionally absent from the staged outputs.
    """
    del hotspot
    outputs: dict[str, tuple[bytes, int]] = {
        DASH: (_patch_dash(dash), 0o755),
        DEVICE: (_patch_device(device), 0o644),
        WIFI_SLEEP: (_upstream_file('usr/libexec/unisoc-modem/wifi-sleep'), 0o755),
        WIFI_SLEEP_POLICY: (_upstream_file('usr/libexec/unisoc-modem/wifi-sleep.uc'), 0o644),
        WIFI_SLEEP_INPUT: (_upstream_file('usr/libexec/unisoc-modem/wifi-sleep-input.uc'), 0o644),
        WIFI_SLEEP_INIT: (_upstream_file('etc/init.d/unisoc-wifi-sleep'), 0o755),
        WIFI_SLEEP_DEFAULTS: (_upstream_file('etc/uci-defaults/98-unisoc-wifi-sleep'), 0o755),
        WIFI_SLEEP_KEYS: (b'display\n', 0o644),
        WIFI_SLEEP_CARD: (_lf((UP / 'htdocs/luci-static/resources/mu300/wifi-sleep.js').read_bytes()), 0o644),
        WIFI_SLEEP_ACL: (
            (json.dumps({
                'luci-app-nx-wifi-sleep': {
                    'description': 'Wi-Fi auto sleep',
                    'read': {'ubus': {'mu300dash': ['wifi_sleep_get']}},
                    'write': {'ubus': {'mu300dash': ['wifi_sleep_set']}},
                }
            }, ensure_ascii=False, indent=2) + '\n').encode('utf8'),
            0o644,
        ),
    }
    for relative in WIFI_SLEEP_HOTPLUGS:
        outputs[relative] = (_upstream_file(relative), 0o755)
    return outputs


def _relative(name):
    relative = PurePosixPath(name)
    if not relative.parts or relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Unsafe offline-root path: ' + name)
    return relative


def _inside(root, name):
    relative = _relative(name)
    path = root.joinpath(*relative.parts)
    resolved = path.resolve(strict=False)
    if resolved != root and not resolved.is_relative_to(root):
        raise ValueError('Path escapes offline root: ' + relative.as_posix())
    return path


def _check_components(root, name, *, output):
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
    return path


def _check_root(root):
    root = Path(root).resolve()
    if root == Path(root.anchor):
        raise ValueError(
            'Refusing to stage the host filesystem root; use an offline root directory')
    marker = _check_components(root, PROFILE_MARKER, output=False)
    if not marker.is_file():
        raise ValueError('Missing offline NX302J profile: ' + PROFILE_MARKER)
    try:
        profile = marker.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError('Cannot read offline NX302J profile: ' + str(exc)) from exc
    if profile != PROFILE:
        raise ValueError(
            'Offline root profile is ' + (profile or '<empty>')
            + ', expected ' + PROFILE)
    return root


def _read_input(root, name):
    path = _check_components(root, name, output=False)
    if not path.is_file():
        raise ValueError('Missing offline-root input: ' + name)
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ValueError('Cannot read offline-root input ' + name + ': ' + str(exc)) from exc


def _expected_files(root):
    return files(_read_input(root, DASH), _read_input(root, DEVICE))


def _ensure_parent(root, name):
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
    return current


def _write_if_changed(root, name, data, mode):
    path = _check_components(root, name, output=True)
    if path.is_file():
        if path.read_bytes() == data:
            if os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
                path.chmod(mode)
            return False
    parent = _ensure_parent(root, name)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.', suffix='.wifi-sleep.tmp', dir=str(parent))
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
        os.chmod(temporary, mode)
        _replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def stage(root):
    """Build the NX302J upstream Wi-Fi sleep files below an offline root."""
    root = _check_root(root)
    outputs = _expected_files(root)
    for name in outputs:
        _check_components(root, name, output=True)
    changed = []
    for name, (data, mode) in outputs.items():
        if _write_if_changed(root, name, data, mode):
            changed.append(name)
    return {
        'root': str(root),
        'files': tuple(outputs),
        'changed': tuple(changed),
    }


def check(root):
    """Verify the NX302J Wi-Fi sleep files without modifying the offline root."""
    root = _check_root(root)
    outputs = _expected_files(root)
    issues = []
    for name, (data, mode) in outputs.items():
        path = _check_components(root, name, output=True)
        if not path.is_file():
            issues.append('missing:' + name)
            continue
        try:
            current = path.read_bytes()
        except OSError as exc:
            issues.append('unreadable:' + name + ':' + str(exc))
            continue
        if current != data:
            issues.append('mismatch:' + name)
        elif os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
            issues.append('mode:' + name)
    return {
        'root': str(root),
        'files': tuple(outputs),
        'issues': tuple(issues),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path,
                        help='existing NX302J OpenWrt offline root')
    parser.add_argument('--check', action='store_true',
                        help='verify the managed files without writing')
    args = parser.parse_args(argv)
    try:
        report = check(args.root) if args.check else stage(args.root)
    except (OSError, UnicodeError, ValueError) as exc:
        print('wifi-sleep-stage: ' + str(exc), file=sys.stderr)
        return 2
    if args.check:
        if report['issues']:
            print(
                'NX302J Wi-Fi sleep check failed: files='
                + str(len(report['files'])) + ' issues='
                + ','.join(report['issues']),
                file=sys.stderr,
            )
            return 2
        print('NX302J Wi-Fi sleep check passed: files=' + str(len(report['files'])))
        return 0
    print(
        'NX302J Wi-Fi sleep staged: files=' + str(len(report['files']))
        + ' changed=' + ('yes' if report['changed'] else 'no'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
