"""Offline tests for NX302J upstream sysupgrade and container helper staging."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
MODULE_PATH = HERE / 'stage.py'
GUARD = TOP / 'openwrt/overlay/usr/libexec/e5-sysupgrade'
CONTAINER_SETUP = TOP / 'openwrt/overlay/usr/libexec/e5-container-setup'
DOCKERD = TOP / 'openwrt/overlay/usr/libexec/e5-dockerd'


def _load_stage():
    name = 'nx302j_stage_release_helpers_for_tests'
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('Cannot load ' + str(MODULE_PATH))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


stage = _load_stage()


class ReleaseHelperStagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='nx-release-helpers-')
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_preserves_stock_and_installs_upstream_guard_and_helpers(self):
        stock = self.root / 'sbin/sysupgrade'
        stock.parent.mkdir(parents=True)
        stock.write_bytes(b'#!/bin/sh\n# stock OpenWrt sysupgrade fixture\n')
        report = stage.stage_upstream_release_helpers(self.root)
        guard = GUARD.read_bytes().replace(b'\r\n', b'\n')
        self.assertEqual((self.root / 'sbin/sysupgrade.openwrt').read_bytes(),
                         b'#!/bin/sh\n# stock OpenWrt sysupgrade fixture\n')
        self.assertEqual((self.root / 'sbin/sysupgrade').read_bytes(), guard)
        self.assertEqual((self.root / 'usr/libexec/e5-sysupgrade').read_bytes(), guard)
        self.assertEqual(
            (self.root / 'usr/libexec/e5-container-setup').read_bytes(),
            CONTAINER_SETUP.read_bytes().replace(b'\r\n', b'\n'),
        )
        self.assertEqual(
            (self.root / 'usr/libexec/e5-dockerd').read_bytes(),
            DOCKERD.read_bytes().replace(b'\r\n', b'\n'),
        )
        self.assertEqual(
            set(report['changed']),
            {
                'sbin/sysupgrade.openwrt',
                'sbin/sysupgrade',
                'usr/libexec/e5-sysupgrade',
                'usr/libexec/e5-container-setup',
                'usr/libexec/e5-dockerd',
            },
        )
        if os.name != 'nt':
            for relative in (
                'sbin/sysupgrade.openwrt',
                'sbin/sysupgrade',
                'usr/libexec/e5-sysupgrade',
                'usr/libexec/e5-container-setup',
                'usr/libexec/e5-dockerd',
            ):
                mode = stat.S_IMODE((self.root / relative).stat().st_mode)
                self.assertEqual(mode, 0o755, relative)

    def test_second_run_is_idempotent(self):
        stock = self.root / 'sbin/sysupgrade'
        stock.parent.mkdir(parents=True)
        stock.write_bytes(b'#!/bin/sh\n# stock fixture\n')
        stage.stage_upstream_release_helpers(self.root)
        report = stage.stage_upstream_release_helpers(self.root)
        self.assertEqual(report['changed'], ())

    def test_missing_stock_does_not_install_guard_over_missing_backup(self):
        report = stage.stage_upstream_release_helpers(self.root)
        self.assertFalse((self.root / 'sbin/sysupgrade').exists())
        self.assertFalse((self.root / 'sbin/sysupgrade.openwrt').exists())
        self.assertTrue((self.root / 'usr/libexec/e5-sysupgrade').is_file())
        self.assertNotIn('sbin/sysupgrade', report['changed'])

    def test_existing_openwrt_backup_is_never_overwritten(self):
        stock = self.root / 'sbin/sysupgrade'
        backup = self.root / 'sbin/sysupgrade.openwrt'
        stock.parent.mkdir(parents=True)
        stock.write_bytes(b'#!/bin/sh\n# new stock fixture\n')
        backup.write_bytes(b'#!/bin/sh\n# preserved stock fixture\n')
        stage.stage_upstream_release_helpers(self.root)
        self.assertEqual(backup.read_bytes(), b'#!/bin/sh\n# preserved stock fixture\n')
        self.assertEqual(
            (self.root / 'sbin/sysupgrade').read_bytes(),
            GUARD.read_bytes().replace(b'\r\n', b'\n'),
        )


if __name__ == '__main__':
    unittest.main()
