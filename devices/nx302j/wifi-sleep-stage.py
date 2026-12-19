#!/usr/bin/env python3
"""Stage the upstream Wi-Fi sleep card for the c13 standalone AP owner.

The command-line entry point only updates an existing NX302J offline root.  It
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

HERE = Path(__file__).resolve().parent
UP = HERE.parents[1] / 'openwrt/luci-app-t551m'
DASH = 'usr/libexec/rpcd/mu300dash'
DEVICE = 'www/luci-static/resources/view/mu300/device.js'
HOT = 'opt/nx-e5/nx-hotspot.uc'
PROFILE = 'nx302j'
PROFILE_MARKER = 'etc/e5/device-profile'


def after(text, anchor, insert):
    if text.count(anchor) != 1:
        raise ValueError('Unrecognized standalone AP base: ' + anchor[:32])
    return text.replace(anchor,anchor+insert)


def files(dash, device, hotspot):
    entry = dash.decode()
    source = (UP/'root'/DASH).read_text(encoding='utf8')
    if 'wifi_sleep_' not in entry:
        for key in ('"traffic_import":', 'case "$2" in traffic_export)'):
            hits = [s for s in entry.splitlines(True) if key in s]
            if len(hits)!=1: raise ValueError(key)
            if key.startswith('case'):
                pos = entry.index(hits[0]);anchor = entry[pos:entry.index('            ;;\n',pos)+len('            ;;\n')]
                lines = [x for x in source.splitlines(True) if x.lstrip().startswith(('wifi_sleep_get)', 'wifi_sleep_set)'))]
            else:
                anchor = hits[0]
                lines = [x for x in source.splitlines(True) if x.lstrip().startswith(('"wifi_sleep_get"','"wifi_sleep_set"'))]
            if len(lines)!=2: raise ValueError('Wi-Fi sleep RPC shape changed')
            entry=after(entry,anchor,''.join(lines))
    for name in ('get','set'):
        if entry.count('wifi_sleep_'+name)!=2:raise ValueError('Incomplete Wi-Fi sleep RPC')
    view=device.decode()
    if 'WifiSleep' not in view:
        view=after(view,"'require mu300.network-performance as NetworkPerformance';", "\n'require mu300.wifi-sleep as WifiSleep';")
        view=after(view,'this._networkPerformance = NetworkPerformance.mount(root);','\n\t\tthis._wifiSleep = WifiSleep.mount(root);')
        view=after(view,'if (this._networkPerformance) this._networkPerformance.dispose();','\n\t\tif (this._wifiSleep) this._wifiSleep.dispose();')
    acl={'luci-app-nx-wifi-sleep':{'description':'Wi-Fi auto sleep','read':{'ubus':{'mu300dash':['wifi_sleep_get']}},'write':{'ubus':{'mu300dash':['wifi_sleep_set']}}}}
    return {DASH:(entry.encode(),0o755), DEVICE:(view.encode(),0o644), HOT:(hotspot,0o644),
            'www/luci-static/resources/mu300/wifi-sleep.js':((UP/'htdocs/luci-static/resources/mu300/wifi-sleep.js').read_text(encoding='utf8').encode(),0o644),
            'usr/share/rpcd/acl.d/luci-app-nx-wifi-sleep.json':(json.dumps(acl).encode(),0o644),
            'usr/libexec/unisoc-modem/wifi-sleep.uc':((UP/'root/usr/libexec/unisoc-modem/wifi-sleep.uc').read_text(encoding='utf8').encode(),0o644),
            'usr/libexec/unisoc-modem/wifi-sleep':((HERE/'wifi-sleep-cli.uc').read_text(encoding='utf8').encode(),0o755)}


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
    return files(
        _read_input(root, DASH),
        _read_input(root, DEVICE),
        _read_input(root, HOT),
    )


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
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def stage(root):
    """Build the seven NX302J Wi-Fi sleep files below an offline root."""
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
    parser.add_argument(
        '--root', required=True, type=Path,
        help='existing NX302J OpenWrt offline root')
    parser.add_argument(
        '--check', action='store_true',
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
