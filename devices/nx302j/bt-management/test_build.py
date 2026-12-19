#!/usr/bin/env python3
"""Offline regression tests for the NX302J Bluetooth management repair."""

from __future__ import annotations

import importlib.util
import io
import os
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


def _load_builder():
    spec = importlib.util.spec_from_file_location('nx302j_bt_build', HERE / 'build.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILD = _load_builder()

LAUNCHER = """#!/usr/bin/python3
import glob
import runpy
import sys
sys.dont_write_bytecode = True
BASE = '/usr/lib/unisoc-bluetooth'
sys.path[:0] = [BASE] + sorted(glob.glob(BASE + '/vendor/*.whl'))
runpy.run_path(BASE + '/daemon.py', run_name='__main__')
"""

RPC = """#!/usr/bin/python3
READ = ('status', 'gatt_list','templates','advertising_list')
WRITE = ('save', 'power', 'visibility', 'scan', 'pair', 'pair_reply', 'connect',
         'disconnect', 'forget', 'trust', 'read', 'write', 'notify', 'serial_write',
         'spp_services', 'backup','restore','proxy_key','apply_template',
         'import_templates','command','advertising_save','advertising_delete',
         'advertising_start','advertising_stop')
client.connect('/run/unisoc-bluetooth/control.sock')
print('bluetooth_service_unavailable')
"""

INIT = """#!/bin/sh /etc/rc.common
START=65
STOP=15
USE_PROCD=1
start_service() {
    procd_set_param command /usr/sbin/unisoc-bluetooth
    procd_set_param command /usr/bin/ucode /usr/lib/unisoc-bluetooth/events.uc
}
"""


def make_root(parent: Path) -> Path:
    root = parent / 'root'
    files = {
        'etc/e5/device-profile': BUILD.PROFILE + '\n',
        'usr/sbin/unisoc-bluetooth': LAUNCHER,
        'usr/libexec/rpcd/unisoc-bluetooth': RPC,
        'etc/init.d/unisoc-bluetooth': INIT,
        'usr/lib/unisoc-bluetooth/daemon.py': '# upstream daemon\n',
        'usr/lib/unisoc-bluetooth/transport.py': '# upstream transport\n',
        'usr/lib/unisoc-bluetooth/events.uc': '// upstream events\n',
        'etc/init.d/unisoc-bt-transport': '#!/bin/sh\n',
        'etc/init.d/e5-bt': '#!/bin/sh\n',
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
    return root


class BuildTests(unittest.TestCase):
    def test_archive_fixes_modes_and_adds_only_upstream_service_links(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            output = Path(folder) / 'bt-management.tgz'
            report = BUILD.build_archive(root, output)
            verified = BUILD.verify_archive(output)

            self.assertEqual(report['files'][0]['mode'], '0755')
            self.assertEqual(verified['symlinks'], dict(BUILD.SERVICE_LINKS))
            original = {}
            for relative in BUILD.EXECUTABLES:
                original[relative] = (root / relative).read_bytes()

            with tarfile.open(output, 'r:gz') as archive:
                members = {member.name: member for member in archive.getmembers()}
                self.assertEqual(
                    set(members),
                    set(BUILD.EXECUTABLES) | {'etc/rc.d/S65unisoc-bluetooth',
                                               'etc/rc.d/K15unisoc-bluetooth'},
                )
                for relative in BUILD.EXECUTABLES:
                    member = members[relative]
                    self.assertTrue(member.isfile())
                    self.assertEqual(member.mode, 0o755)
                    self.assertEqual(member.mtime, 0)
                    self.assertEqual(archive.extractfile(member).read(), original[relative])
                for relative, target in BUILD.SERVICE_LINKS:
                    member = members[relative]
                    self.assertTrue(member.issym())
                    self.assertEqual(member.linkname, target)
                for forbidden in (
                    'usr/lib/unisoc-bluetooth/transport.py',
                    'etc/init.d/unisoc-bt-transport',
                    'etc/init.d/e5-bt',
                    'lib/modules',
                    'firmware',
                ):
                    self.assertNotIn(forbidden, members)

    def test_build_is_deterministic_and_does_not_modify_source_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            before = {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob('*') if path.is_file()
            }
            first = Path(folder) / 'first.tgz'
            second = Path(folder) / 'second.tgz'
            BUILD.build_archive(root, first)
            BUILD.build_archive(root, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            after = {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob('*') if path.is_file()
            }
            self.assertEqual(after, before)
            self.assertFalse((root / 'etc/rc.d').exists())

    def test_wrong_board_and_missing_upstream_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            (root / BUILD.PROFILE_PATH).write_text('mu300\n', encoding='utf-8')
            with self.assertRaisesRegex(BUILD.RepairError, 'not an NX302J'):
                BUILD.inspect_root(root)
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            (root / 'usr/libexec/rpcd/unisoc-bluetooth').unlink()
            with self.assertRaisesRegex(BUILD.RepairError, 'Missing managed source'):
                BUILD.inspect_root(root)

    def test_drifted_service_or_rpc_is_not_silently_replaced(self):
        cases = (
            ('usr/sbin/unisoc-bluetooth', LAUNCHER.replace(
                "runpy.run_path(BASE + '/daemon.py', run_name='__main__')",
                "print('other service')")),
            ('usr/libexec/rpcd/unisoc-bluetooth', RPC.replace("'status',", "'other',")),
            ('etc/init.d/unisoc-bluetooth', INIT + 'btattach -B /dev/ttyBT0\n'),
        )
        for relative, text in cases:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as folder:
                root = make_root(Path(folder))
                (root / relative).write_text(text, encoding='utf-8', newline='\n')
                with self.assertRaises(BUILD.RepairError):
                    BUILD.inspect_root(root)

    def test_archive_verifier_rejects_extra_paths_and_wrong_modes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            good = Path(folder) / 'good.tgz'
            BUILD.build_archive(root, good)

            with tarfile.open(good, 'r:gz') as source:
                payload = {
                    member.name: (
                        member,
                        source.extractfile(member).read() if member.isfile() else None,
                    )
                    for member in source.getmembers()
                }

            bad_mode = Path(folder) / 'bad-mode.tgz'
            with tarfile.open(bad_mode, 'w:gz') as archive:
                for name, (member, data) in payload.items():
                    copy = tarfile.TarInfo(name)
                    copy.mode = 0o644 if name == 'usr/sbin/unisoc-bluetooth' else member.mode
                    copy.linkname = member.linkname
                    copy.type = member.type
                    copy.size = len(data) if data is not None else 0
                    archive.addfile(copy, io.BytesIO(data) if data is not None else None)
            with self.assertRaisesRegex(BUILD.RepairError, 'mode 0755'):
                BUILD.verify_archive(bad_mode)

            extra = Path(folder) / 'extra.tgz'
            with tarfile.open(extra, 'w:gz') as archive:
                for name, (member, data) in payload.items():
                    archive.addfile(member, io.BytesIO(data) if data is not None else None)
                info = tarfile.TarInfo('etc/init.d/unisoc-bt-transport')
                info.mode = 0o755
                info.size = 1
                archive.addfile(info, io.BytesIO(b'x'))
            with self.assertRaisesRegex(BUILD.RepairError, 'unowned path'):
                BUILD.verify_archive(extra)

    @unittest.skipIf(os.name == 'nt', 'POSIX modes are checked inside the Linux/WSL build root')
    def test_staged_root_check_and_second_transport_rejection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            for relative in BUILD.EXECUTABLES:
                (root / relative).chmod(0o755)
            rc = root / 'etc/rc.d'
            rc.mkdir()
            for name, target in BUILD.SERVICE_LINKS:
                os.symlink(target, root / name)
            BUILD.check_staged_root(root)
            os.symlink('../init.d/unisoc-bt-transport', rc / 'S64unisoc-bt-transport')
            with self.assertRaisesRegex(BUILD.RepairError, 'Second controller transport'):
                BUILD.check_staged_root(root)

    def test_upstream_startup_only_requests_transport_when_bluez_has_no_adapter(self):
        reference = HERE.parents[3] / 'reference/mu300-u30pro/openwrt/overlay'
        daemon = reference / 'usr/lib/unisoc-bluetooth/daemon.py'
        bluez = reference / 'usr/lib/unisoc-bluetooth/bluez.py'
        transport = reference / 'usr/lib/unisoc-bluetooth/transport.py'
        if not daemon.is_file():
            self.skipTest('reference source checkout is not present')
        daemon_text = daemon.read_text(encoding='utf-8')
        bluez_text = bluez.read_text(encoding='utf-8')
        transport_text = transport.read_text(encoding='utf-8')
        self.assertIn("adapters = self.bluez.snapshot()['adapters']", daemon_text)
        self.assertIn("'/etc/init.d/unisoc-bt-transport', 'start'", daemon_text)
        self.assertIn("if self.objects[path][ADAPTER].get('Powered') == enabled:", bluez_text)
        self.assertIn("run('/opt/mu300/bin/mu300-bt-init'", transport_text)
        self.assertIn("profile == 'mu300-pcie'", transport_text)

    def test_real_upstream_reference_files_pass_the_build_contract(self):
        reference = HERE.parents[3] / 'reference/mu300-u30pro/openwrt/overlay'
        if not (reference / 'usr/sbin/unisoc-bluetooth').is_file():
            self.skipTest('reference source checkout is not present')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'root'
            files = tuple(BUILD.EXECUTABLES) + tuple(BUILD.REQUIRED_SUPPORT)
            for relative in files:
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(reference / relative, target)
            marker = root / BUILD.PROFILE_PATH
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(BUILD.PROFILE + '\n', encoding='utf-8')
            output = Path(folder) / 'reference.tgz'
            BUILD.build_archive(root, output)
            BUILD.verify_archive(output)


if __name__ == '__main__':
    unittest.main(verbosity=2)
