#!/usr/bin/env python3
"""Offline tests for the NX302J upstream Wi-Fi sleep offline-root builder."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import stat
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
UPSTREAM = TOP / 'openwrt/luci-app-t551m'
UPSTREAM_DEVICE = UPSTREAM / 'htdocs/luci-static/resources/view/mu300/device.js'
MODULE = runpy.run_path(str(HERE / 'wifi-sleep-stage.py'))

DASH = 'usr/libexec/rpcd/mu300dash'
DEVICE = 'www/luci-static/resources/view/mu300/device.js'
HOT = 'opt/nx-e5/nx-hotspot.uc'
OUTPUTS = {
    DASH,
    DEVICE,
    'www/luci-static/resources/mu300/wifi-sleep.js',
    'usr/share/rpcd/acl.d/luci-app-nx-wifi-sleep.json',
    'usr/libexec/unisoc-modem/wifi-sleep',
    'usr/libexec/unisoc-modem/wifi-sleep.uc',
    'usr/libexec/unisoc-modem/wifi-sleep-input.uc',
    'etc/init.d/unisoc-wifi-sleep',
    'etc/uci-defaults/98-unisoc-wifi-sleep',
    'usr/share/unisoc-wifi-sleep/keys',
    'etc/hotplug.d/power_supply/90-unisoc-wifi-sleep',
    'etc/hotplug.d/extcon/90-unisoc-wifi-sleep',
    'etc/hotplug.d/input/90-unisoc-wifi-sleep',
}


def put(root, name, data):
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.replace('\r\n', '\n').encode('utf-8')
    path.write_bytes(data)
    return path


def make_root(parent):
    root = Path(parent) / 'root'
    put(root, 'etc/e5/device-profile', 'nx302j\n')
    put(root, DASH, (UPSTREAM / 'root' / DASH).read_bytes())
    put(root, DEVICE, UPSTREAM_DEVICE.read_bytes())
    put(root, 'etc/config/unrelated', b'keep-user-settings\n')
    put(root, 'etc/config/wireless', b"config wifi-device 'radio0'\n\toption channel '36'\n")
    return root


def snapshot(root, *, mtime=True):
    state = {}
    for path in sorted(Path(root).rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            mode = stat.S_IMODE(path.stat().st_mode)
            if mtime:
                state[relative] = (
                    'file', path.read_bytes(), mode, path.stat().st_mtime_ns)
            else:
                state[relative] = ('file', path.read_bytes(), mode)
    return state


def run_cli(*arguments):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = MODULE['main'](list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


class FilesContract(unittest.TestCase):
    def test_files_installs_upstream_event_service_and_forwards_dash(self):
        dash = (UPSTREAM / 'root' / DASH).read_bytes()
        device = UPSTREAM_DEVICE.read_bytes()

        outputs = MODULE['files'](dash, device, b'# deprecated standalone fixture\n')

        self.assertEqual(set(outputs), OUTPUTS)
        self.assertNotIn(HOT, outputs)
        self.assertNotIn('usr/libexec/unisoc-modem/wifi-sleep-cli', outputs)
        self.assertEqual(outputs[DASH][1], 0o755)
        self.assertEqual(outputs[DEVICE][1], 0o644)
        self.assertEqual(outputs['usr/libexec/unisoc-modem/wifi-sleep'][1], 0o755)
        self.assertEqual(outputs['etc/init.d/unisoc-wifi-sleep'][1], 0o755)
        for hotplug in (
            'etc/hotplug.d/power_supply/90-unisoc-wifi-sleep',
            'etc/hotplug.d/extcon/90-unisoc-wifi-sleep',
            'etc/hotplug.d/input/90-unisoc-wifi-sleep',
        ):
            self.assertEqual(outputs[hotplug][1], 0o755)
        self.assertEqual(outputs['usr/share/unisoc-wifi-sleep/keys'], (b'display\n', 0o644))
        self.assertIn(b'wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;', outputs[DASH][0])
        self.assertIn(b'wifi_sleep_set) ucode "$DASH/wifi-sleep" set "$(inp \'@.minutes\')" ;;',
                      outputs[DASH][0])
        self.assertNotIn(b'wifi-sleep-cli', outputs[DASH][0])
        self.assertNotIn(b'nx-hotspot', outputs[DASH][0])
        self.assertEqual(
            outputs['usr/libexec/unisoc-modem/wifi-sleep'],
            ((UPSTREAM / 'root/usr/libexec/unisoc-modem/wifi-sleep').read_bytes()
             .replace(b'\r\n', b'\n'), 0o755),
        )

        repeated = MODULE['files'](outputs[DASH][0], outputs[DEVICE][0])
        self.assertEqual(repeated, outputs)
        acl = json.loads(outputs['usr/share/rpcd/acl.d/luci-app-nx-wifi-sleep.json'][0])
        self.assertEqual(acl['luci-app-nx-wifi-sleep']['read']['ubus']['mu300dash'], ['wifi_sleep_get'])
        self.assertEqual(acl['luci-app-nx-wifi-sleep']['write']['ubus']['mu300dash'], ['wifi_sleep_set'])

    def test_files_patches_old_dash_without_overwriting_wireless_uci(self):
        dash = b'#!/bin/sh\ncase "$2" in\n\t"traffic_import": { "slot": "String" },\n'
        # A real old dash has both declaration and dispatch anchors; use the
        # upstream source with its two forwarding lines removed.
        source = (UPSTREAM / 'root' / DASH).read_text(encoding='utf8')
        source = source.replace('\t"wifi_sleep_get": { },\n', '')
        source = source.replace('\t"wifi_sleep_set": { "minutes": "String" },\n', '')
        source = source.replace('        wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;\n', '')
        source = source.replace(
            '        wifi_sleep_set) ucode "$DASH/wifi-sleep" set "$(inp \'@.minutes\')" ;;\n', '')
        outputs = MODULE['files'](source.encode(), UPSTREAM_DEVICE.read_bytes())
        self.assertIn(b'wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;', outputs[DASH][0])
        self.assertIn(b'wifi_sleep_set) ucode "$DASH/wifi-sleep" set', outputs[DASH][0])


class OfflineRootStage(unittest.TestCase):
    def test_stage_writes_only_managed_files_and_is_idempotent(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wifi-sleep-') as folder:
            root = make_root(folder)
            unrelated = root / 'etc/config/unrelated'
            unrelated_before = (unrelated.read_bytes(), unrelated.stat().st_mtime_ns)
            wireless = root / 'etc/config/wireless'
            wireless_before = wireless.read_bytes()

            report = MODULE['stage'](root)

            self.assertEqual(set(report['files']), OUTPUTS)
            self.assertTrue(report['changed'])
            expected = MODULE['files'](
                (UPSTREAM / 'root' / DASH).read_bytes(),
                UPSTREAM_DEVICE.read_bytes(),
            )
            for name, (data, mode) in expected.items():
                target = root / name
                self.assertEqual(target.read_bytes(), data)
                if os.name != 'nt':
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)
            self.assertEqual((unrelated.read_bytes(), unrelated.stat().st_mtime_ns), unrelated_before)
            self.assertEqual(wireless.read_bytes(), wireless_before)
            self.assertFalse((root / HOT).exists())

            first = snapshot(root)
            second = MODULE['stage'](root)
            checked = MODULE['check'](root)
            self.assertEqual(second['changed'], ())
            self.assertEqual(checked['issues'], ())
            self.assertEqual(snapshot(root), first)

    def test_bad_profile_or_input_is_rejected_before_managed_writes(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wifi-sleep-') as folder:
            base = Path(folder)
            wrong = make_root(base / 'wrong')
            (wrong / 'etc/e5/device-profile').write_text('changxing60\n')
            before = snapshot(wrong)
            with self.assertRaisesRegex(ValueError, 'expected nx302j'):
                MODULE['stage'](wrong)
            self.assertEqual(snapshot(wrong), before)

            missing = make_root(base / 'missing')
            (missing / 'etc/e5/device-profile').unlink()
            before = snapshot(missing)
            with self.assertRaisesRegex(ValueError, 'profile'):
                MODULE['stage'](missing)
            self.assertEqual(snapshot(missing), before)

            malformed = make_root(base / 'malformed')
            (malformed / DASH).write_bytes(b'not a dashboard\n')
            before = snapshot(malformed)
            with self.assertRaisesRegex(ValueError, 'Wi-Fi sleep anchor|Incomplete'):
                MODULE['stage'](malformed)
            self.assertEqual(snapshot(malformed), before)
            for name in OUTPUTS - {DASH, DEVICE}:
                self.assertFalse((malformed / name).exists())

            host_root = Path(base).anchor
            with self.assertRaisesRegex(ValueError, 'host filesystem root'):
                MODULE['stage'](host_root)

    def test_cli_stage_check_and_failure_are_offline(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wifi-sleep-') as folder:
            root = make_root(folder)
            code, output, error = run_cli('--root', str(root), '--check')
            self.assertEqual(code, 2)
            self.assertEqual(output, '')
            self.assertIn('check failed', error)
            self.assertFalse((root / 'usr/libexec/unisoc-modem/wifi-sleep').exists())

            code, output, error = run_cli('--root', str(root))
            self.assertEqual(code, 0, error)
            self.assertIn('files=' + str(len(OUTPUTS)), output)
            self.assertIn('changed=yes', output)

            code, output, error = run_cli('--root', str(root))
            self.assertEqual(code, 0, error)
            self.assertIn('changed=no', output)

            code, output, error = run_cli('--root', str(root), '--check')
            self.assertEqual(code, 0, error)
            self.assertIn('check passed', output)

            code, output, error = run_cli('--root', str(Path(folder) / 'does-not-exist'))
            self.assertEqual(code, 2)
            self.assertEqual(output, '')
            self.assertIn('wifi-sleep-stage:', error)

    def test_symlinked_output_parent_cannot_escape_root(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wifi-sleep-') as folder:
            base = Path(folder)
            root = make_root(base)
            outside = base / 'outside'
            outside.mkdir()
            parent = root / 'usr/share'
            parent.mkdir(parents=True)
            try:
                (parent / 'rpcd').symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest('directory symlinks unavailable: ' + str(exc))
            with self.assertRaisesRegex(ValueError, 'escapes offline root|symlink'):
                MODULE['stage'](root)
            self.assertEqual(list(outside.iterdir()), [])

    def test_builder_has_no_device_network_or_service_execution(self):
        source = (HERE / 'wifi-sleep-stage.py').read_text(encoding='utf-8')
        for forbidden in ('subprocess', 'socket', 'urllib', 'os.system', 'Popen', 'adb ', 'ssh '):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == '__main__':
    unittest.main()
