"""Offline checks for NX302J legacy CPU voltage staging cleanup."""

from __future__ import annotations

import os
from pathlib import Path
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
STAGE = runpy.run_path(str(HERE / 'stage.py'))


def symlinks_supported():
    try:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'target'
            target.write_bytes(b'x')
            link = Path(directory) / 'link'
            os.symlink(str(target), str(link))
            return os.path.islink(link)
    except (OSError, NotImplementedError):
        return False


SYMLINKS_SUPPORTED = symlinks_supported()


def put(root, relative, data):
    path = root.joinpath(*relative.split('/'))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def snapshot(root):
    state = {}
    for path in sorted(Path(root).rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            state[relative] = ('file', path.read_bytes())
        elif path.is_dir():
            state[relative] = ('dir',)
    return state


class LegacyCpuVoltageCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_cleanup_removes_exact_retired_paths_and_preserves_upstream_cpu(self):
        legacy_files = (
            'etc/init.d/nx-voltage',
            'opt/nx-e5/nx-voltage.uc',
            'etc/init.d/unisoc-cpu',
        )
        for relative in legacy_files:
            put(self.root, relative, b'legacy\n')
        for relative in (
            'etc/init.d/e5-cpu',
            'etc/init.d/unisoc-cpu-cores',
            'etc/init.d/unisoc-cpu-idle',
        ):
            put(self.root, relative, b'upstream\n')
        removed_links = (
            ('S99nx-voltage', '../init.d/nx-voltage'),
            ('K89nx-voltage', '../init.d/nx-voltage'),
            ('S99unisoc-cpu', '../init.d/unisoc-cpu'),
            ('K89unisoc-cpu', '../init.d/unisoc-cpu'),
        )
        kept_links = (
            ('S13e5-cpu', '../init.d/e5-cpu'),
            ('S99unisoc-cpu-cores', '../init.d/unisoc-cpu-cores'),
            ('S99unisoc-cpu-idle', '../init.d/unisoc-cpu-idle'),
        )
        if SYMLINKS_SUPPORTED:
            rc_dir = self.root / 'etc/rc.d'
            rc_dir.mkdir(parents=True, exist_ok=True)
            for name, target in removed_links + kept_links:
                os.symlink(target, rc_dir / name)
        expected = sorted(
            list(legacy_files)
            + (['etc/rc.d/' + name for name, _target in removed_links]
               if SYMLINKS_SUPPORTED else [])
        )
        removed = STAGE['cleanup_legacy_cpu_voltage'](self.root)
        self.assertEqual(removed, tuple(expected))
        for relative in expected:
            self.assertFalse(
                os.path.lexists(self.root.joinpath(*relative.split('/'))),
                relative,
            )
        for relative in (
            'etc/init.d/e5-cpu',
            'etc/init.d/unisoc-cpu-cores',
            'etc/init.d/unisoc-cpu-idle',
        ):
            self.assertTrue(self.root.joinpath(*relative.split('/')).is_file())
        if SYMLINKS_SUPPORTED:
            for name, target in kept_links:
                self.assertEqual(
                    os.readlink(self.root / 'etc/rc.d' / name),
                    target,
                )
        self.assertEqual(STAGE['cleanup_legacy_cpu_voltage'](self.root), ())

    @unittest.skipUnless(SYMLINKS_SUPPORTED, 'requires symlink support')
    def test_wrong_retired_service_link_target_is_rejected_without_changes(self):
        put(self.root, 'etc/init.d/nx-voltage', b'legacy\n')
        put(self.root, 'etc/init.d/unisoc-cpu', b'legacy\n')
        put(self.root, 'opt/nx-e5/nx-voltage.uc', b'legacy\n')
        rc_dir = self.root / 'etc/rc.d'
        rc_dir.mkdir(parents=True, exist_ok=True)
        os.symlink('../init.d/other', rc_dir / 'S99nx-voltage')
        before = snapshot(self.root)
        with self.assertRaisesRegex(
            ValueError, 'Unexpected retired NX CPU voltage link target'
        ):
            STAGE['cleanup_legacy_cpu_voltage'](self.root)
        self.assertEqual(snapshot(self.root), before)

    def test_stage_upstream_services_cleans_legacy_voltage_and_keeps_e5_cpu(self):
        put(self.root, 'etc/e5/device-profile', b'nx302j\n')
        for relative in (
            'etc/init.d/nx-voltage',
            'opt/nx-e5/nx-voltage.uc',
            'etc/init.d/unisoc-cpu',
        ):
            put(self.root, relative, b'legacy\n')
        for relative in (
            'etc/init.d/unisoc-cpu-cores',
            'etc/init.d/unisoc-cpu-idle',
        ):
            put(self.root, relative, b'upstream\n')
        put(
            self.root,
            'etc/init.d/e5-voice-audio',
            b'#!/bin/sh /etc/rc.common\nSTART=98\nSTOP=9\n',
        )
        if SYMLINKS_SUPPORTED:
            rc_dir = self.root / 'etc/rc.d'
            rc_dir.mkdir(parents=True, exist_ok=True)
            os.symlink('../init.d/nx-voltage', rc_dir / 'S99nx-voltage')
            os.symlink('../init.d/nx-voltage', rc_dir / 'K89nx-voltage')
            os.symlink('../init.d/unisoc-cpu', rc_dir / 'S99unisoc-cpu')
            os.symlink('../init.d/unisoc-cpu', rc_dir / 'K89unisoc-cpu')
        report = STAGE['stage_upstream_services'](self.root)
        self.assertEqual(report['status'], 'integrated')
        for relative in (
            'etc/init.d/nx-voltage',
            'opt/nx-e5/nx-voltage.uc',
            'etc/init.d/unisoc-cpu',
        ):
            self.assertIn(relative, report['changed'])
            self.assertFalse(
                os.path.lexists(self.root.joinpath(*relative.split('/'))),
                relative,
            )
        self.assertTrue((self.root / 'etc/init.d/e5-cpu').is_file())
        self.assertTrue((self.root / 'etc/init.d/unisoc-cpu-cores').is_file())
        self.assertTrue((self.root / 'etc/init.d/unisoc-cpu-idle').is_file())
        if SYMLINKS_SUPPORTED:
            self.assertEqual(
                os.readlink(self.root / 'etc/rc.d/S13e5-cpu'),
                '../init.d/e5-cpu',
            )
            self.assertEqual(
                os.readlink(self.root / 'etc/rc.d/K89e5-cpu'),
                '../init.d/e5-cpu',
            )
            self.assertEqual(
                os.readlink(self.root / 'etc/rc.d/S98e5-voice-audio'),
                '../init.d/e5-voice-audio',
            )
            self.assertEqual(
                os.readlink(self.root / 'etc/rc.d/K9e5-voice-audio'),
                '../init.d/e5-voice-audio',
            )
            for name in (
                'S99nx-voltage',
                'K89nx-voltage',
                'S99unisoc-cpu',
                'K89unisoc-cpu',
            ):
                self.assertFalse(
                    os.path.lexists(self.root / 'etc/rc.d' / name),
                    name,
                )


if __name__ == '__main__':
    unittest.main()
