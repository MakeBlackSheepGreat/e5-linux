#!/usr/bin/env python3
"""Offline tests for NX302J 6.18 WLAN autoload ordering; no device access."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import runpy
import stat
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
WLAN_LTS = runpy.run_path(str(HERE / 'wlan-lts.py'))

BT_TEXT = (
    '# NX302J 6.18 Bluetooth (managed by bt-lts.py)\n'
    'wcn_bsp\n'
    'sprdbt_tty\n'
)
TARGET = Path('etc/modules.d/50-nx302j-wlan')


def put(root, relative, data):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')
    path.write_bytes(data)
    return path


def make_root(parent, *, profile='nx302j', bt_text=BT_TEXT):
    root = Path(parent) / 'root'
    put(root, 'etc/e5/device-profile', profile + '\n' if profile is not None else b'')
    if bt_text is not None:
        put(root, 'etc/modules.d/00-nx302j-bt', bt_text)
    return root


def snapshot(root):
    state = {}
    for path in sorted(Path(root).rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            state[relative] = ('file', path.read_bytes(), path.stat().st_mtime_ns)
    return state


def run_cli(*arguments):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = WLAN_LTS['main'](list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


class TestWlanLts(unittest.TestCase):
    def test_accepts_current_bt_lts_managed_module_file(self):
        bt_lts = runpy.run_path(str(HERE / 'bt-lts.py'))
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder, bt_text=bt_lts['MODULE_TEXT'])

            report = WLAN_LTS['stage'](root)

            self.assertTrue(report['changed'])
            self.assertEqual(
                report['module_order'],
                ['wcn_bsp', 'sprdbt_tty', 'sprd_wlan_combo'],
            )
            self.assertEqual(
                (root / TARGET).read_bytes(),
                WLAN_LTS['WLAN_MODULE_TEXT'].encode('utf-8'),
            )

    def test_stage_creates_late_autoload_and_is_idempotent(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            unrelated = put(root, 'etc/modules.d/40-unrelated', 'usb-storage\n')
            unrelated_before = (unrelated.read_bytes(), unrelated.stat().st_mtime_ns)

            first = WLAN_LTS['stage'](root)
            target = root / TARGET

            self.assertTrue(first['changed'])
            self.assertTrue(first['managed'])
            self.assertEqual(first['wlan_provider'], TARGET.as_posix())
            self.assertEqual(first['bt_file'], 'etc/modules.d/00-nx302j-bt')
            self.assertEqual(
                first['module_order'],
                ['wcn_bsp', 'sprdbt_tty', 'sprd_wlan_combo'],
            )
            self.assertEqual(target.read_bytes(), WLAN_LTS['WLAN_MODULE_TEXT'].encode('utf-8'))
            self.assertGreater(target.name, '00-nx302j-bt')
            directives = [
                line.split('#', 1)[0].strip()
                for line in target.read_text(encoding='utf-8').splitlines()
                if line.split('#', 1)[0].strip()
            ]
            self.assertEqual(directives, ['sprd_wlan_combo'])
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
            self.assertEqual(
                (unrelated.read_bytes(), unrelated.stat().st_mtime_ns),
                unrelated_before,
            )

            after_first = snapshot(root)
            second = WLAN_LTS['stage'](root)
            checked = WLAN_LTS['check'](root)

            self.assertFalse(second['changed'])
            self.assertEqual(second['wlan_provider'], TARGET.as_posix())
            self.assertEqual(checked['wlan_provider'], TARGET.as_posix())
            self.assertTrue(checked['managed'])
            self.assertEqual(snapshot(root), after_first)

    def test_missing_or_wrong_bluetooth_dependency_order_is_rejected(self):
        cases = {
            'missing-bt-file': None,
            'empty': '',
            'missing-wcn': 'sprdbt_tty\n',
            'missing-bt-tty': 'wcn_bsp\n',
            'reversed': 'sprdbt_tty\nwcn_bsp\n',
            'duplicate-wcn': 'wcn_bsp\nsprdbt_tty\nwcn_bsp\n',
            'wlan-in-bt': 'wcn_bsp\nsprdbt_tty\nsprd_wlan_combo\n',
            'combined-line': 'wcn_bsp sprdbt_tty\n',
        }
        for name, bt_text in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory(
                prefix='nx302j-wlan-'
            ) as folder:
                root = make_root(folder, bt_text=bt_text)
                before = snapshot(root)

                with self.assertRaisesRegex(ValueError, 'wcn_bsp|sprdbt_tty|Bluetooth'):
                    WLAN_LTS['stage'](root)

                self.assertEqual(snapshot(root), before)
                self.assertFalse((root / TARGET).exists())

    def test_early_wlan_entry_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            put(root, 'etc/modules.d/00-early-wifi', 'sprd_wlan_combo\n')
            before = snapshot(root)

            with self.assertRaisesRegex(ValueError, 'sorts before'):
                WLAN_LTS['stage'](root)

            self.assertEqual(snapshot(root), before)
            self.assertFalse((root / TARGET).exists())

    def test_boot_directory_wcn_entries_are_rejected_and_comments_ignored(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            boot_dir = root / 'etc/modules-boot.d'
            boot_dir.mkdir(parents=True)
            put(root, 'etc/modules-boot.d/10-display', '# sprd_wlan_combo\npanfrost\n')

            report = WLAN_LTS['stage'](root)
            self.assertTrue(report['changed'])

            for name, directive in (
                ('10-wifi', 'sprd_wlan_combo'),
                ('10-bt', 'sprdbt_tty'),
                ('10-wcn', 'wcn_bsp'),
            ):
                with self.subTest(name=name):
                    conflict = put(root, 'etc/modules-boot.d/' + name, directive + '\n')
                    before = snapshot(root)
                    with self.assertRaisesRegex(ValueError, 'Boot module autoload'):
                        WLAN_LTS['check'](root)
                    self.assertEqual(snapshot(root), before)
                    conflict.unlink()

    def test_duplicate_wlan_entries_are_rejected_without_changes(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            put(root, 'etc/modules.d/50-wifi-a', 'sprd_wlan_combo\n')
            put(root, 'etc/modules.d/60-wifi-b', 'sprd_wlan_combo\n')
            before = snapshot(root)

            with self.assertRaisesRegex(ValueError, 'Duplicate sprd_wlan_combo'):
                WLAN_LTS['stage'](root)

            self.assertEqual(snapshot(root), before)
            self.assertFalse((root / TARGET).exists())

            second = root / 'etc/modules.d/50-wifi-a'
            second.write_bytes(b'sprd_wlan_combo\nsprd_wlan_combo\n')
            (root / 'etc/modules.d/60-wifi-b').unlink()
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'Duplicate sprd_wlan_combo'):
                WLAN_LTS['stage'](root)
            self.assertEqual(snapshot(root), before)

    def test_existing_managed_and_external_provider_conflict_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            WLAN_LTS['stage'](root)
            put(root, 'etc/modules.d/60-wifi', 'sprd_wlan_combo\n')
            before = snapshot(root)

            with self.assertRaisesRegex(ValueError, 'Duplicate sprd_wlan_combo'):
                WLAN_LTS['stage'](root)

            self.assertEqual(snapshot(root), before)

    def test_existing_later_provider_is_preserved_without_duplicate(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            external = put(
                root,
                'etc/modules.d/50-wifi',
                '# existing board autoload\nsprd_wlan_combo.ko option=1\n',
            )
            before = snapshot(root)

            report = WLAN_LTS['stage'](root)
            checked = WLAN_LTS['check'](root)

            self.assertFalse(report['changed'])
            self.assertFalse(report['managed'])
            self.assertEqual(report['wlan_provider'], 'etc/modules.d/50-wifi')
            self.assertEqual(checked, {key: report[key] for key in checked})
            self.assertFalse((root / TARGET).exists())
            self.assertEqual(snapshot(root), before)
            self.assertEqual(external.read_bytes(), before['etc/modules.d/50-wifi'][1])

    def test_duplicate_bluetooth_dependency_in_later_file_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            put(root, 'etc/modules.d/50-extra-bt', 'sprdbt_tty\n')
            before = snapshot(root)

            with self.assertRaisesRegex(ValueError, 'duplicates NX302J Bluetooth dependency'):
                WLAN_LTS['stage'](root)

            self.assertEqual(snapshot(root), before)
            self.assertFalse((root / TARGET).exists())

    def test_unexpected_managed_content_is_preserved_and_rejected(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            target = put(
                root,
                TARGET,
                '# local edit\nsprd_wlan_combo\n',
            )
            before = snapshot(root)

            for action in ('check', 'stage'):
                with self.subTest(action=action):
                    with self.assertRaisesRegex(ValueError, 'Unexpected content'):
                        WLAN_LTS[action](root)
                    self.assertEqual(snapshot(root), before)
                    self.assertEqual(target.read_text(encoding='utf-8'), '# local edit\nsprd_wlan_combo\n')

    def test_managed_path_must_be_a_regular_file(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            (root / TARGET).mkdir()
            before = snapshot(root)

            with self.assertRaisesRegex(ValueError, 'not a regular file'):
                WLAN_LTS['stage'](root)

            self.assertEqual(snapshot(root), before)

    def test_symlinked_managed_target_and_escaped_module_dir_are_rejected(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            base = Path(folder)
            root = make_root(base)
            real = put(root, 'etc/modules.d/real-wlan', 'sprd_wlan_combo\n')
            target = root / TARGET
            try:
                target.symlink_to(real.name)
            except OSError as exc:
                self.skipTest('symlinks unavailable: ' + str(exc))
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                WLAN_LTS['stage'](root)
            self.assertEqual(snapshot(root), before)

        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            base = Path(folder)
            outside = base / 'outside'
            put(outside, '00-nx302j-bt', BT_TEXT)
            escaped = base / 'escaped-root'
            put(escaped, 'etc/e5/device-profile', 'nx302j\n')
            (escaped / 'etc').mkdir(parents=True, exist_ok=True)
            try:
                (escaped / 'etc/modules.d').symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest('directory symlinks unavailable: ' + str(exc))
            with self.assertRaisesRegex(ValueError, 'escapes offline root'):
                WLAN_LTS['stage'](escaped)
            self.assertFalse((outside / '50-nx302j-wlan').exists())

    def test_wrong_or_missing_profile_and_host_root_are_rejected(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            base = Path(folder)
            wrong = make_root(base / 'wrong', profile='changxing60')
            before = snapshot(wrong)
            with self.assertRaisesRegex(ValueError, 'expected nx302j'):
                WLAN_LTS['stage'](wrong)
            self.assertEqual(snapshot(wrong), before)

            missing = make_root(base / 'missing', profile=None)
            (missing / 'etc/e5/device-profile').unlink()
            with self.assertRaisesRegex(ValueError, 'profile'):
                WLAN_LTS['stage'](missing)

            host_root = Path(base).anchor
            with self.assertRaisesRegex(ValueError, 'host filesystem root'):
                WLAN_LTS['stage'](host_root)

    def test_cli_check_is_read_only_and_stage_reports_provider(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-wlan-') as folder:
            root = make_root(folder)
            before = snapshot(root)

            code, output, error = run_cli('--root', str(root), '--check')
            self.assertEqual(code, 2)
            self.assertEqual(output, '')
            self.assertIn('error:', error)
            self.assertEqual(snapshot(root), before)
            self.assertFalse((root / TARGET).exists())

            code, output, error = run_cli('--root', str(root))
            self.assertEqual(code, 0, error)
            self.assertIn('staged', output)
            self.assertIn('provider=etc/modules.d/50-nx302j-wlan', output)
            self.assertIn('managed=yes', output)
            self.assertIn('changed=yes', output)
            self.assertIn('wcn_bsp -> sprdbt_tty -> sprd_wlan_combo', output)

            code, output, error = run_cli('--root', str(root), '--check')
            self.assertEqual(code, 0, error)
            self.assertIn('check passed', output)
            self.assertIn('managed=yes', output)
            self.assertNotIn('changed=', output)

    def test_staging_helper_contains_no_module_removal_or_device_operations(self):
        source = (HERE / 'wlan-lts.py').read_text(encoding='utf-8')
        for forbidden in (
            'rmmod',
            'modprobe -r',
            'subprocess',
            'socket',
            'urllib',
            'os.system',
            'Popen',
            '/dev/',
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)
        self.assertGreater(
            WLAN_LTS['WLAN_MODULE_FILE'].name,
            WLAN_LTS['BT_MODULE_FILE'].name,
        )
        self.assertEqual(
            WLAN_LTS['MODULE_ORDER'],
            ('wcn_bsp', 'sprdbt_tty', 'sprd_wlan_combo'),
        )


if __name__ == '__main__':
    unittest.main()
