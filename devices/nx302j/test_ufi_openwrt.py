#!/usr/bin/env python3
"""Offline regression tests for the pinned UFI-TOOLS OpenWrt stager."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import runpy
import shutil
import stat
import struct
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
STAGE = runpy.run_path(str(HERE / 'ufi-openwrt.py'))
PLUGIN = TOP / 'third_party/ufi-tools-openwrt'


def fake_vroot() -> bytes:
    data = bytearray(128)
    data[:6] = b'\x7fELF\x02\x01'
    struct.pack_into('<H', data, 18, 183)
    return bytes(data)


class UfiOpenWrtStageTests(unittest.TestCase):
    def test_stages_pinned_plugin_with_native_modes_and_links(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-ufi-stage-') as temporary:
            base = Path(temporary)
            root = base / 'root'
            root.mkdir()
            (root / 'etc/e5').mkdir(parents=True)
            (root / 'etc/e5/device-profile').write_text('nx302j\n')
            vroot = base / 'ufi-vroot'
            vroot.write_bytes(fake_vroot())
            report = STAGE['stage'](root, vroot, PLUGIN)
            self.assertEqual(report['status'], 'integrated')
            self.assertEqual(report['plugin_commit'], STAGE['PLUGIN_COMMIT'])
            self.assertEqual(report['files'], 76)
            expected_exec = (
                'etc/init.d/ufi-tools',
                'etc/uci-defaults/95-ufi-tools',
                'usr/libexec/ufi-tools/daemon.uc',
                'usr/libexec/ufi-tools/vroot-mgr',
                'usr/libexec/ufi-tools/shims/getprop',
                'usr/libexec/ufi-tools/bin/busybox',
                'usr/libexec/ufi-tools/bionic/bin/linker64',
                'usr/share/ufi-tools/www/cgi-bin/ufi-api',
                'usr/bin/ufi-vroot',
            )
            for relative in expected_exec:
                path = root / relative
                self.assertTrue(path.is_file(), relative)
                if os.name != 'nt':
                    self.assertEqual(
                        stat.S_IMODE(path.stat().st_mode), 0o755, relative
                    )
            config = root / 'etc/config/ufi_tools'
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
                self.assertEqual(
                    stat.S_IMODE((root / 'etc/ufi-tools').stat().st_mode), 0o700
                )
            self.assertEqual((root / 'usr/bin/ufi-vroot').read_bytes(), fake_vroot())
            self.assertEqual(
                (root / 'etc/rc.d/S92ufi-tools').readlink().as_posix(),
                '../init.d/ufi-tools',
            )
            self.assertEqual(
                (root / 'etc/rc.d/K15ufi-tools').readlink().as_posix(),
                '../init.d/ufi-tools',
            )
            second = STAGE['stage'](root, vroot, PLUGIN)
            self.assertEqual(second['changed'], ())

    def test_preserves_existing_ufi_config_and_rejects_wrong_plugin_tree(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-ufi-preserve-') as temporary:
            base = Path(temporary)
            root = base / 'root'
            root.mkdir()
            (root / 'etc/e5').mkdir(parents=True)
            (root / 'etc/e5/device-profile').write_text('nx302j\n')
            (root / 'etc/config').mkdir()
            (root / 'etc/config/ufi_tools').write_text('user-setting\n')
            vroot = base / 'ufi-vroot'
            vroot.write_bytes(fake_vroot())
            STAGE['stage'](root, vroot, PLUGIN)
            self.assertEqual(
                (root / 'etc/config/ufi_tools').read_text(),
                'user-setting\n',
            )
            copy = base / 'plugin'
            shutil.copytree(PLUGIN / 'files', copy / 'files')
            path = copy / 'files/usr/share/ucode/ufi_tools/router.uc'
            path.write_bytes(path.read_bytes() + b'\n// drift\n')
            with self.assertRaisesRegex(ValueError, 'source tree hash mismatch'):
                STAGE['stage'](root, vroot, copy)

    def test_rejects_wrong_profile_and_non_aarch64_vroot(self):
        with tempfile.TemporaryDirectory(prefix='nx302j-ufi-invalid-') as temporary:
            base = Path(temporary)
            root = base / 'root'
            root.mkdir()
            (root / 'etc/e5').mkdir(parents=True)
            (root / 'etc/e5/device-profile').write_text('changxing60\n')
            vroot = base / 'ufi-vroot'
            vroot.write_bytes(fake_vroot())
            with self.assertRaisesRegex(ValueError, 'another board'):
                STAGE['stage'](root, vroot, PLUGIN)
            (root / 'etc/e5/device-profile').write_text('nx302j\n')
            vroot.write_bytes(b'not an ELF')
            with self.assertRaisesRegex(ValueError, 'aarch64 ELF'):
                STAGE['stage'](root, vroot, PLUGIN)


if __name__ == '__main__':
    unittest.main()
