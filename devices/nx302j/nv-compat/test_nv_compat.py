#!/usr/bin/env python3
"""Offline tests for the NX302J e5-nv read-only compatibility layer."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
UPSTREAM_ROOT = E5_ROOT / 'openwrt/luci-app-t551m/root'
UPSTREAM_RPC = UPSTREAM_ROOT / 'usr/libexec/rpcd/e5-nv'
UPSTREAM_ACL = UPSTREAM_ROOT / 'usr/share/rpcd/acl.d/e5-nv.json'
UPSTREAM_PERSISTENCE = UPSTREAM_ROOT / 'usr/lib/e5/nv_persistence.py'


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError('cannot load ' + str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


NV = load_module('nx302j_e5_nv', HERE / 'e5_nv.py')
STAGE = load_module('nx302j_nv_stage', HERE / 'stage.py')


def upstream_methods() -> dict:
    tree = ast.parse(UPSTREAM_PERSISTENCE.read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'METHODS':
                    value = ast.literal_eval(node.value)
                    if isinstance(value, dict):
                        return value
    raise AssertionError('upstream METHODS assignment not found')


def make_root(parent: Path) -> Path:
    root = parent / 'root'
    files = {
        'etc/e5/device-profile': b'nx302j\n',
        'etc/e5/modem-slot': b'b\n',
        'etc/e5-nv/last-sync.json': json.dumps({
            'direction': 'from-original',
            'time': 123,
            'ok': True,
            'reboot_required': True,
            'error': 'nv_interrupted_recovered',
            'backup': '/etc/e5-nv/backups/SECRET_BACKUP_ID',
            'cause': 'SECRET_CAUSE',
            'boot_id': '11111111-1111-1111-1111-111111111111',
        }).encode(),
        'run/e5-nv/job.json': json.dumps({
            'id': 'a' * 24,
            'state': 'running',
            'operation': 'sync',
            'phase': 'backup',
            'error': 'nv_busy',
            'result': {'download': '/tmp/SECRET_DOWNLOAD.tar.gz'},
        }).encode(),
        'proc/sys/kernel/random/boot_id':
            b'22222222-2222-2222-2222-222222222222\n',
        'opt/e5/nv/nr_fixnv1_a': b'SECRET_IMEI_AND_CALIBRATION',
        'opt/e5/nv/nr_fixnv2_a': b'SECRET_REDUNDANT_NV',
        'opt/e5/nv/calinv': b'SECRET_CALINV',
        'opt/e5/nv/factory-sha256.json': b'{"secret":"SECRET_HASH"}',
        'etc/e5-nv/backups/20261025-123456-012345abcdef/record.json':
            b'{"work":{"nr_fixnv1_a":"SECRET_BACKUP_HASH"}}',
        'usr/libexec/rpcd/e5-nv': UPSTREAM_RPC.read_bytes(),
        'usr/share/rpcd/acl.d/e5-nv.json': UPSTREAM_ACL.read_bytes(),
        'usr/lib/e5/nv_persistence.py': b'# keep upstream module unchanged\n',
        'dev/mmcblk0p1': b'SECRET_BLOCK_DEVICE',
        'sys/class/block/mmcblk0p1/uevent': b'PARTNAME=nr_fixnv1_a\n',
    }
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def snapshot(root: Path) -> dict[str, tuple[str, bytes | str]]:
    result = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ('link', os.readlink(path))
        elif path.is_file():
            result[relative] = ('file', path.read_bytes())
    return result


def call_cli(module, argv: list[str], payload: str, root: Path):
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = module.main(
            argv, stdin=io.StringIO(payload), root=root,
        )
    return code, json.loads(stdout.getvalue())


class InterfaceTests(unittest.TestCase):
    def test_method_schema_matches_upstream_changxing60_source(self):
        self.assertEqual(NV.METHODS, upstream_methods())
        self.assertEqual(
            set(NV.ALLOWED_METHODS), {'status'},
        )
        self.assertEqual(
            NV.DISABLED_METHODS,
            set(NV.METHODS).difference(NV.ALLOWED_METHODS),
        )

    def test_cli_list_is_exact_upstream_schema(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = NV.main(['e5-nv', 'list'], stdin=io.StringIO(''))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), upstream_methods())


class SafeStatusTests(unittest.TestCase):
    def test_status_returns_sanitized_metadata_without_sensitive_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            opened = []
            real_open = os.open

            def tracked_open(path, flags, *args, **kwargs):
                opened.append(Path(path))
                return real_open(path, flags, *args, **kwargs)

            with mock.patch.object(NV.os, 'open', side_effect=tracked_open):
                result = NV.dispatch('status', {}, root)

            self.assertTrue(result['ok'])
            self.assertTrue(result['read_only'])
            self.assertTrue(result['initialized'])
            self.assertTrue(result['busy'])
            self.assertEqual(result['profile'], 'nx302j')
            self.assertEqual(result['firmware_slot'], 'b')
            self.assertFalse(result['validated'])
            self.assertFalse(result['work_validated'])
            self.assertFalse(result['original_validated'])
            self.assertFalse(result['can_import'])
            self.assertFalse(result['can_export'])
            self.assertEqual(result['reason'], 'nv_read_only')
            self.assertEqual(result['import_reason'], 'nv_read_only')
            self.assertEqual(result['export_reason'], 'nv_read_only')
            self.assertNotIn('imei', result)
            self.assertNotIn('comparison', result)
            self.assertNotIn('backup_path', result)
            self.assertEqual(result['last_sync']['direction'], 'from-original')
            self.assertEqual(result['last_sync']['time'], 123)
            self.assertFalse(result['last_sync']['reboot_required'])
            self.assertEqual(result['last_sync']['error'], 'nv_interrupted_recovered')
            self.assertEqual(result['job'], {
                'id': 'a' * 24,
                'state': 'running',
                'operation': 'sync',
                'phase': 'backup',
                'error': 'nv_busy',
            })

            serialized = json.dumps(result)
            for forbidden in (
                'SECRET_BACKUP_ID',
                'SECRET_CAUSE',
                'SECRET_DOWNLOAD',
                'SECRET_IMEI',
                'SECRET_CALINV',
                'SECRET_HASH',
                'SECRET_BACKUP_HASH',
                'SECRET_BLOCK_DEVICE',
                '11111111-1111-1111-1111-111111111111',
            ):
                self.assertNotIn(forbidden, serialized)

            allowed_names = {
                'device-profile',
                'modem-slot',
                'android-firmware-slot',
                'last-sync.json',
                'job.json',
                'boot_id',
            }
            self.assertTrue(opened)
            self.assertTrue(
                all(path.name in allowed_names for path in opened),
                [str(path) for path in opened],
            )
            for path in opened:
                parts = path.parts
                self.assertNotIn('nv', parts)
                self.assertNotIn('backups', parts)
                self.assertNotIn('dev', parts)
                self.assertNotIn('block', parts)

    def test_status_does_not_require_optional_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'root'
            marker = root / 'etc/e5/device-profile'
            marker.parent.mkdir(parents=True)
            marker.write_text('nx302j\n', encoding='utf-8')
            result = NV.dispatch('status', {}, root)
            self.assertTrue(result['ok'])
            self.assertEqual(result['profile'], 'nx302j')
            self.assertEqual(result['firmware_slot'], '')
            self.assertFalse(result['initialized'])
            self.assertEqual(result['last_sync'], {})
            self.assertEqual(result['job'], {})
            self.assertFalse(result['busy'])

    def test_status_refuses_symlinked_metadata_without_reading_target(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = make_root(base)
            outside = base / 'outside.json'
            outside.write_text(json.dumps({
                'direction': 'from-original',
                'backup': 'SECRET_SYMLINK_TARGET',
            }), encoding='utf-8')
            target = root / 'etc/e5-nv/last-sync.json'
            target.unlink()
            try:
                target.symlink_to(outside)
            except OSError as error:
                self.skipTest('symlink creation unavailable: ' + str(error))
            result = NV.dispatch('status', {}, root)
            self.assertTrue(result['ok'])
            self.assertEqual(result['last_sync'], {})
            self.assertEqual(result['reason'], 'nv_unsafe_path')
            self.assertNotIn('SECRET_SYMLINK_TARGET', json.dumps(result))

    def test_disabled_methods_reject_before_any_filesystem_access(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            dangerous = {
                'preview': {'direction': 'to-original'},
                'sync': {
                    'direction': 'to-original',
                    'token': 'x',
                    'confirmation': 'yes',
                    'conflict_ack': True,
                },
                'backups': {},
                'delete_backup': {
                    'id': '20261025-123456-012345abcdef',
                    'confirmation': 'yes',
                },
                'compress_backup': {
                    'id': '20261025-123456-012345abcdef',
                    'confirmation': 'yes',
                },
                'manual_backup': {},
                'prepare_download': {
                    'id': '20261025-123456-012345abcdef',
                },
            }
            self.assertEqual(set(dangerous), set(NV.DISABLED_METHODS))
            with (
                mock.patch.object(NV.os, 'open', side_effect=AssertionError('open')),
                mock.patch.object(NV.os, 'lstat', side_effect=AssertionError('lstat')),
            ):
                for method, data in dangerous.items():
                    result = NV.dispatch(method, data, root)
                    self.assertEqual(
                        result,
                        {'ok': False, 'error': 'nv_read_only'},
                        method,
                    )

    def test_cli_call_errors_and_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            code, result = call_cli(
                NV, ['e5-nv', 'call', 'status'], '{}', root,
            )
            self.assertEqual(code, 0)
            self.assertTrue(result['ok'])
            code, result = call_cli(
                NV, ['e5-nv', 'call', 'sync'], '{}', root,
            )
            self.assertEqual(code, 0)
            self.assertEqual(result['error'], 'nv_read_only')
            code, result = call_cli(
                NV, ['e5-nv', 'call', 'unknown'], '{}', root,
            )
            self.assertEqual(code, 0)
            self.assertEqual(result['error'], 'nv_invalid_method')
            code, result = call_cli(
                NV, ['e5-nv', 'call', 'status'], '[]', root,
            )
            self.assertEqual(code, 0)
            self.assertEqual(result['error'], 'nv_invalid_request')
            code, result = call_cli(
                NV, ['e5-nv', 'call', 'status'], '{bad json', root,
            )
            self.assertEqual(code, 0)
            self.assertEqual(result['error'], 'nv_operation_failed')
            code, result = call_cli(
                NV, ['e5-nv', 'call', 'status'], 'x' * 4097, root,
            )
            self.assertEqual(code, 0)
            self.assertEqual(result['error'], 'nv_invalid_request')

    def test_runtime_source_has_no_upstream_write_imports_or_nv_paths(self):
        text = (HERE / 'e5_nv.py').read_text(encoding='utf-8')
        for token in STAGE.FORBIDDEN_SAFE_TOKENS:
            self.assertNotIn(token, text)

    def test_standalone_script_uses_root_override_for_offline_tests(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            env = dict(os.environ, NX302J_NV_ROOT=str(root))
            result = subprocess.run(
                [sys.executable, str(HERE / 'e5_nv.py'), 'call', 'status'],
                input='{}',
                text=True,
                encoding='utf-8',
                capture_output=True,
                env=env,
                timeout=15,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data['profile'], 'nx302j')
            self.assertTrue(data['read_only'])


class StagingTests(unittest.TestCase):
    def test_stage_installs_rpc_acl_and_read_only_policy_with_modes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            before = snapshot(root)
            report = STAGE.stage(root)
            after = snapshot(root)
            changed = {
                name for name in set(before) | set(after)
                if before.get(name) != after.get(name)
            }
            self.assertEqual(
                changed,
                {STAGE.RPC_PATH, STAGE.ACL_PATH, STAGE.READ_ONLY_MARKER},
            )
            self.assertEqual(set(report['changed']), changed)
            rpc = root / STAGE.RPC_PATH
            acl = root / STAGE.ACL_PATH
            self.assertEqual(
                rpc.read_bytes(),
                (HERE / 'e5_nv.py').read_bytes().replace(b'\r\n', b'\n'),
            )
            self.assertEqual(
                json.loads(acl.read_text(encoding='utf-8')),
                json.loads((HERE / 'acl.json').read_text(encoding='utf-8')),
            )
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(rpc.stat().st_mode), 0o755)
                self.assertEqual(stat.S_IMODE(acl.stat().st_mode), 0o644)
                self.assertEqual(
                    stat.S_IMODE((root / STAGE.READ_ONLY_MARKER).stat().st_mode),
                    0o644,
                )
            self.assertEqual(STAGE.check(root)['issues'], ())
            self.assertFalse((root / 'etc/e5-nv/writeback.json').exists())

    def test_stage_is_idempotent_and_check_detects_drift(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            STAGE.stage(root)
            after_first = snapshot(root)
            second = STAGE.stage(root)
            self.assertEqual(second['changed'], ())
            self.assertEqual(snapshot(root), after_first)
            (root / STAGE.ACL_PATH).write_text('{}\n', encoding='utf-8')
            self.assertIn(
                'mismatch:' + STAGE.ACL_PATH,
                STAGE.check(root)['issues'],
            )

    def test_wrong_profile_missing_inputs_and_symlinks_are_rejected_before_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            (root / 'etc/e5/device-profile').write_text(
                'changxing60\n', encoding='utf-8',
            )
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'expected nx302j'):
                STAGE.stage(root)
            self.assertEqual(snapshot(root), before)

        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            (root / STAGE.RPC_PATH).unlink()
            with self.assertRaisesRegex(ValueError, 'Missing offline-root input'):
                STAGE.stage(root)

        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            target = root / STAGE.ACL_PATH
            target.unlink()
            try:
                target.symlink_to(root / 'missing-acl')
            except OSError as error:
                self.skipTest('symlink creation unavailable: ' + str(error))
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                STAGE.stage(root)
            self.assertEqual(snapshot(root), before)

    def test_upstream_drift_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            rpc = root / STAGE.RPC_PATH
            rpc.write_text(
                rpc.read_text(encoding='utf-8').replace(
                    'dispatch(sys.argv[2], data)', 'print("drift")',
                ),
                encoding='utf-8',
            )
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'upstream e5-nv RPC layout'):
                STAGE.stage(root)
            self.assertEqual(snapshot(root), before)

        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            acl = root / STAGE.ACL_PATH
            data = json.loads(acl.read_text(encoding='utf-8'))
            data['e5-nv']['write']['ubus']['e5-nv'].append('status')
            acl.write_text(json.dumps(data), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'write method list'):
                STAGE.stage(root)

    def test_safe_acl_grants_only_readonly_status(self):
        acl = json.loads((HERE / 'acl.json').read_text(encoding='utf-8'))
        group = acl['e5-nv']
        self.assertEqual(group['read'], {
            'ubus': {'e5-nv': ['status']},
        })
        self.assertEqual(group['write'], {})
        text = json.dumps(acl)
        for forbidden in (
            'preview',
            'sync',
            'backups',
            'delete_backup',
            'compress_backup',
            'manual_backup',
            'prepare_download',
            'cgi-io',
            'download',
        ):
            self.assertNotIn(forbidden, text)

    def test_current_repository_upstream_files_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            (root / STAGE.RPC_PATH).write_bytes(UPSTREAM_RPC.read_bytes())
            (root / STAGE.ACL_PATH).write_bytes(UPSTREAM_ACL.read_bytes())
            STAGE.stage(root)
            self.assertEqual(STAGE.check(root)['issues'], ())


if __name__ == '__main__':
    unittest.main(verbosity=2)
