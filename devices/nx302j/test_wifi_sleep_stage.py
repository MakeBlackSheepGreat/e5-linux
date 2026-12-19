#!/usr/bin/env python3
"""Offline tests for the NX302J Wi-Fi sleep offline-root builder."""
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
    HOT,
    'www/luci-static/resources/mu300/wifi-sleep.js',
    'usr/share/rpcd/acl.d/luci-app-nx-wifi-sleep.json',
    'usr/libexec/unisoc-modem/wifi-sleep.uc',
    'usr/libexec/unisoc-modem/wifi-sleep',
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
    put(root, HOT, b'# NX302J standalone hotspot fixture\n')
    put(root, 'etc/config/unrelated', b'keep-user-settings\n')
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
    def test_files_keeps_the_seven_file_contract_and_is_idempotent(self):
        dash = (UPSTREAM / 'root' / DASH).read_bytes()
        device = UPSTREAM_DEVICE.read_bytes()
        hotspot = b'# standalone hotspot\n'

        outputs = MODULE['files'](dash, device, hotspot)

        self.assertEqual(set(outputs), OUTPUTS)
        self.assertEqual(len(outputs), 7)
        self.assertEqual(outputs[DASH][1], 0o755)
        self.assertEqual(outputs[DEVICE][1], 0o644)
        self.assertEqual(outputs[HOT], (hotspot, 0o644))
        self.assertEqual(outputs['usr/libexec/unisoc-modem/wifi-sleep'][1], 0o755)
        self.assertNotIn('etc/init.d/unisoc-wifi-sleep', outputs)
        self.assertNotIn('etc/hotplug.d/power_supply/90-unisoc-wifi-sleep', outputs)

        repeated = MODULE['files'](
            outputs[DASH][0], outputs[DEVICE][0], outputs[HOT][0])
        self.assertEqual(repeated, outputs)
        acl = json.loads(
            outputs['usr/share/rpcd/acl.d/luci-app-nx-wifi-sleep.json'][0])
        self.assertEqual(
            acl['luci-app-nx-wifi-sleep']['read']['ubus']['mu300dash'],
            ['wifi_sleep_get'])
        self.assertEqual(
            acl['luci-app-nx-wifi-sleep']['write']['ubus']['mu300dash'],
            ['wifi_sleep_set'])


class OfflineRootStage(unittest.TestCase):
    def test_stage_writes_only_the_managed_files_and_is_idempotent(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wifi-sleep-') as folder:
            root = make_root(folder)
            unrelated = root / 'etc/config/unrelated'
            unrelated_before = (unrelated.read_bytes(), unrelated.stat().st_mtime_ns)

            report = MODULE['stage'](root)

            self.assertEqual(set(report['files']), OUTPUTS)
            self.assertTrue(report['changed'])
            expected = MODULE['files'](
                (UPSTREAM / 'root' / DASH).read_bytes(),
                UPSTREAM_DEVICE.read_bytes(),
                b'# NX302J standalone hotspot fixture\n',
            )
            for name, (data, mode) in expected.items():
                target = root / name
                self.assertEqual(target.read_bytes(), data)
                if os.name != 'nt':
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)
            self.assertEqual(
                (unrelated.read_bytes(), unrelated.stat().st_mtime_ns),
                unrelated_before,
            )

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
            with self.assertRaisesRegex(ValueError, r'traffic_import'):
                MODULE['stage'](malformed)
            self.assertEqual(snapshot(malformed), before)
            for name in OUTPUTS - {DASH, DEVICE, HOT}:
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
            self.assertIn('files=7', output)
            self.assertIn('changed=yes', output)

            code, output, error = run_cli('--root', str(root))
            self.assertEqual(code, 0, error)
            self.assertIn('files=7', output)
            self.assertIn('changed=no', output)

            code, output, error = run_cli('--root', str(root), '--check')
            self.assertEqual(code, 0, error)
            self.assertIn('check passed', output)

            code, output, error = run_cli(
                '--root', str(Path(folder) / 'does-not-exist'))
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

    def test_builder_has_no_device_network_or_service_operations(self):
        source = (HERE / 'wifi-sleep-stage.py').read_text(encoding='utf-8')
        for forbidden in (
            'subprocess',
            'socket',
            'urllib',
            'os.system',
            'Popen',
            '/dev/',
            'adb ',
            'ssh ',
            'ubus send',
            '/etc/init.d/unisoc-wifi-sleep',
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == '__main__':
    unittest.main()
