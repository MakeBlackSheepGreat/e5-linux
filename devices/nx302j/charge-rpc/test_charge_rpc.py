#!/usr/bin/env python3
"""Offline tests for the upstream e5-charge RPC and NX302J board dispatch."""
from __future__ import annotations

import ast
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
NX_DIR = HERE.parent
E5_ROOT = HERE.parents[2]
WORKSPACE = HERE.parents[3]
UPSTREAM_ROOT = E5_ROOT / 'openwrt' / 'luci-app-t551m'
UPSTREAM_RPCD = UPSTREAM_ROOT / 'root/usr/libexec/rpcd/e5-charge'
UPSTREAM_E5_CHARGE = UPSTREAM_ROOT / 'root/usr/lib/e5/e5_charge.py'
UPSTREAM_ACL = UPSTREAM_ROOT / 'root/usr/share/rpcd/acl.d/luci-app-mu300.json'
UPSTREAM_VIEW = (
    UPSTREAM_ROOT / 'htdocs/luci-static/resources/mu300/charge.js'
)
NATIVE_DIR = WORKSPACE / 'tools' / 'nx-display'
if str(NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(NATIVE_DIR))

import test_nx_charge_main as policy_harness

STAGE = runpy.run_path(str(HERE / 'stage.py'))
RAW_POLICY = (HERE / 'nx-charge.uc').read_bytes()
ITEMS = STAGE['files'](RAW_POLICY)
GENERATED_E5_CHARGE = ITEMS['usr/lib/e5/e5_charge.py'][0]
RPCD_SHIM = ITEMS['usr/libexec/rpcd/e5-charge'][0]

UCODE_GET = ['/usr/bin/ucode', '/usr/libexec/e5-charge-cli.uc', 'get']
CLI_PREFIX = [
    '/usr/bin/flock', '-n', '/run/e5-charge.lock',
    '/usr/bin/ucode', '/usr/libexec/e5-charge-cli.uc',
]
UPSTREAM_METHODS = {
    'get': {},
    'configure': {'enabled': '', 'start': '', 'stop': '', 'power_on': ''},
    'full_once': {},
}
NX_METHODS = {
    **UPSTREAM_METHODS,
    'pause': {},
    'resume': {},
}
NX_FIELDS = {
    'ok',
    'supported',
    'available',
    'capacity',
    'current_ma',
    'status',
    'online',
    'enabled',
    'start',
    'stop',
    'power_on',
    'full_once',
    'paused',
    'stopped',
    'reason',
    'pending',
    'nx_gate',
    'charge_type',
}

NODE = shutil.which('node')


def posixish(path):
    return '/' + str(path).replace('\\', '/').lstrip('/')


def full_charge_state(**overrides):
    value = {
        'ok': True,
        'supported': True,
        'available': True,
        'capacity': 80,
        'current_ma': 500.0,
        'status': 'Charging',
        'online': True,
        'enabled': True,
        'start': 70,
        'stop': 80,
        'power_on': True,
        'full_once': False,
        'paused': False,
        'stopped': False,
        'reason': '',
        'pending': False,
        'nx_gate': True,
        'charge_type': 'Fast',
    }
    value.update(overrides)
    return value


def fake_fcntl_module():
    module = types.ModuleType('fcntl')
    module.LOCK_EX = 2
    module.LOCK_NB = 4
    module.flock = lambda _lock, _flags: None
    return module


def load_e5_charge(source, *, profile=''):
    """Execute a module with a controlled device-profile read."""
    module = types.ModuleType('e5_charge')
    real_read_text = Path.read_text

    def fake_read_text(path, *args, **kwargs):
        if posixish(path) == '/etc/e5/device-profile':
            if profile is None:
                raise FileNotFoundError(str(path))
            return profile
        return real_read_text(path, *args, **kwargs)

    with mock.patch.dict(sys.modules, {'fcntl': fake_fcntl_module()}), \
            mock.patch.object(Path, 'read_text', fake_read_text):
        exec(compile(source, 'e5_charge.py', 'exec'), module.__dict__)
    return module


def run_rpcd(module, argv, payload=''):
    """Run the installed upstream rpcd shim against a test module."""
    if isinstance(payload, (dict, list, int, float, bool)) or payload is None:
        payload = json.dumps(payload)
    output = io.StringIO()
    with mock.patch.dict(sys.modules, {'e5_charge': module}), \
            mock.patch.object(sys, 'argv', ['e5-charge', *argv]), \
            mock.patch.object(sys, 'stdin', io.StringIO(payload or '')), \
            mock.patch.object(sys, 'path', list(sys.path)), \
            redirect_stdout(output):
        exec(
            compile(RPCD_SHIM, '/usr/libexec/rpcd/e5-charge', 'exec'),
            {'__name__': '__main__'},
        )
    return json.loads(output.getvalue())


def dispatch_with_run(module, method, data, *, stdout='{"ok":true}',
                      returncode=0, error=None):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, dict(kwargs)))
        if error is not None:
            raise error
        return subprocess.CompletedProcess(args, returncode, stdout, '')

    with mock.patch.object(module.subprocess, 'run', side_effect=fake_run):
        result = module.dispatch(method, data)
    return result, calls


def rpc_with_run(module, method, payload='{}', *, stdout='', returncode=0,
                 error=None):
    def fake_run(args, **kwargs):
        if error is not None:
            raise error
        return subprocess.CompletedProcess(args, returncode, stdout, '')

    with mock.patch.object(module.subprocess, 'run', side_effect=fake_run):
        return run_rpcd(module, ['call', method], payload)


def assert_fixed_cli_call(test, calls, expected_argv, *, reload=False):
    test.assertEqual(len(calls), 2 if reload else 1)
    argv, kwargs = calls[0]
    test.assertIsInstance(argv, list)
    test.assertEqual(argv, expected_argv)
    test.assertIs(kwargs.get('shell', False), False)
    test.assertIs(kwargs['capture_output'], True)
    test.assertIs(kwargs['text'], True)
    test.assertEqual(kwargs['timeout'], 8)
    test.assertNotIn('input', kwargs)
    if reload:
        reload_argv, reload_kwargs = calls[1]
        test.assertEqual(reload_argv, ['/etc/init.d/e5-charge', 'reload'])
        test.assertIs(reload_kwargs.get('shell', False), False)
        test.assertIs(reload_kwargs['capture_output'], True)
        test.assertIs(reload_kwargs['text'], True)
        test.assertEqual(reload_kwargs['timeout'], 8)


def prepare_upstream_environment(module, lock_path, calls):
    module.LOCK = lock_path
    module.available = lambda: True
    files = {
        posixish(module.BAT / 'capacity'): '72\n',
        posixish(module.BAT / 'current_now'): '500000\n',
        posixish(module.BAT / 'status'): 'Charging\n',
        posixish(module.SUPPLY / 'usb' / 'online'): '1\n',
        posixish(module.SUPPLY / 'ac' / 'online'): '0\n',
        posixish(module.STATE / 'stopped'): '0\n',
    }
    options = {
        'enabled': '1',
        'start': '65',
        'stop': '85',
        'power_on': '0',
        'full_once': '0',
    }

    def fake_read(path, default=''):
        return files.get(posixish(path), default)

    module.read = fake_read
    module.fcntl.flock = lambda _lock, _flags: None

    def fake_run(args, **kwargs):
        calls.append((list(args), dict(kwargs)))
        if args[:3] == ['uci', '-q', 'get']:
            key = args[3].rsplit('.', 1)[-1]
            return subprocess.CompletedProcess(
                args, 0, options.get(key, '') + '\n', ''
            )
        return subprocess.CompletedProcess(args, 0, '', '')

    module.run = fake_run


class UpstreamContractTests(unittest.TestCase):
    def test_rpcd_entry_is_the_exact_upstream_shim(self):
        data, mode = ITEMS['usr/libexec/rpcd/e5-charge']
        self.assertEqual(
            data,
            UPSTREAM_RPCD.read_bytes().replace(b'\r\n', b'\n'),
        )
        self.assertEqual(mode, 0o755)
        self.assertIn(b'from e5_charge import METHODS, dispatch', data)
        self.assertEqual(
            ITEMS['usr/libexec/rpcd/e5-charge'][0],
            RPCD_SHIM,
        )

    def test_generated_python_is_syntax_valid_and_only_appends_nx_dispatch(self):
        source, mode = ITEMS['usr/lib/e5/e5_charge.py']
        baseline = UPSTREAM_E5_CHARGE.read_bytes().replace(b'\r\n', b'\n')
        self.assertEqual(mode, 0o644)
        self.assertTrue(source.startswith(baseline))
        newline = b'\r\n' if b'\r\n' in baseline else b'\n'
        extension = source[len(baseline):]
        self.assertTrue(extension.startswith(newline))
        extension = extension[len(newline):]
        self.assertTrue(
            extension.startswith(b'# NX302J board dispatch extension.')
        )
        self.assertNotIn(b'BAT = Path(', extension)
        self.assertNotIn(b'def status():', extension)
        self.assertNotIn(b'def dispatch(method, data):\n    if method', extension)
        self.assertEqual(extension.count(b'def dispatch('), 1)
        ast.parse(source.decode('utf-8'))

    def test_targets_preserve_native_policy_and_omit_web_override_and_nx_acl(self):
        expected = {
            'usr/libexec/e5-charge-core.uc',
            'usr/libexec/e5-charge-cli.uc',
            'opt/nx-e5/nx-charge.uc',
            'usr/lib/e5/e5_charge.py',
            'usr/libexec/e5-charge',
            'etc/init.d/e5-charge',
            'usr/libexec/rpcd/e5-charge',
        }
        self.assertEqual(set(ITEMS), expected)
        self.assertNotIn(
            'www/luci-static/resources/mu300/charge.js', ITEMS
        )
        self.assertNotIn(
            'usr/share/rpcd/acl.d/luci-app-nx-charge.json', ITEMS
        )
        self.assertNotIn('usr/libexec/rpcd/mu300-charge', ITEMS)
        self.assertFalse((HERE / 'charge-dispatch.uc').exists())

        for name, (data, mode) in ITEMS.items():
            expected_mode = 0o755 if name in (
                'usr/libexec/rpcd/e5-charge',
                'usr/libexec/e5-charge',
                'etc/init.d/e5-charge',
            ) else 0o644
            self.assertEqual(mode, expected_mode, name)

        self.assertEqual(
            ITEMS['usr/libexec/e5-charge-core.uc'][0],
            RAW_POLICY,
        )
        self.assertEqual(
            ITEMS['usr/libexec/e5-charge-cli.uc'],
            ITEMS['opt/nx-e5/nx-charge.uc'],
        )
        policy = ITEMS['usr/libexec/e5-charge-core.uc'][0].decode('utf-8')
        self.assertIn("PKG = 'e5-charge'", policy)
        self.assertIn('export function controller(', policy)
        self.assertNotIn('MU300_CHARGE_', policy)
        self.assertNotIn('/run/mu300/', policy)
        cli = ITEMS['usr/libexec/e5-charge-cli.uc'][0].decode('utf-8')
        self.assertIn(
            "import { controller } from '/usr/libexec/e5-charge-core.uc';",
            cli,
        )
        self.assertNotIn('export ', cli)
        self.assertNotIn('function applyCharge(', cli)
        self.assertNotIn("PKG = 'e5-charge'", cli)
        init = ITEMS['etc/init.d/e5-charge'][0].decode('utf-8')
        self.assertIn('procd_set_param command /usr/libexec/e5-charge', init)
        wrapper = ITEMS['usr/libexec/e5-charge'][0].decode('utf-8')
        self.assertIn("from './e5-charge-core.uc'", wrapper)

    def test_generation_is_deterministic(self):
        self.assertEqual(ITEMS, STAGE['files'](RAW_POLICY))

    def test_parent_stage_cleanup_preserves_upstream_web_and_acl(self):
        parent = runpy.run_path(str(NX_DIR / 'stage.py'))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            preserved = {
                'usr/share/rpcd/acl.d/luci-app-mu300.json':
                    UPSTREAM_ACL.read_bytes(),
                'www/luci-static/resources/mu300/charge.js':
                    UPSTREAM_VIEW.read_bytes(),
                'usr/lib/e5/e5_charge.py': GENERATED_E5_CHARGE,
                'usr/libexec/rpcd/e5-charge': RPCD_SHIM,
            }
            for relative, data in preserved.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            legacy = root / 'usr/share/rpcd/acl.d/luci-app-nx-charge.json'
            legacy.write_text('{}\n', encoding='utf-8')

            removed = parent['cleanup_legacy_mu300_runtime'](root)
            self.assertIn(
                'usr/share/rpcd/acl.d/luci-app-nx-charge.json',
                removed,
            )
            self.assertFalse(legacy.exists())
            for relative, data in preserved.items():
                self.assertEqual((root / relative).read_bytes(), data, relative)

    def test_parent_stage_charge_rpc_installs_only_the_new_outputs(self):
        parent = runpy.run_path(str(NX_DIR / 'stage.py'))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            upstream_acl = root / 'usr/share/rpcd/acl.d/luci-app-mu300.json'
            upstream_acl.parent.mkdir(parents=True, exist_ok=True)
            upstream_acl.write_bytes(UPSTREAM_ACL.read_bytes())
            upstream_view = (
                root / 'www/luci-static/resources/mu300/charge.js'
            )
            upstream_view.parent.mkdir(parents=True, exist_ok=True)
            upstream_view.write_bytes(UPSTREAM_VIEW.read_bytes())

            report = parent['stage_charge_rpc'](root)
            self.assertEqual(set(report['files']), set(ITEMS))
            self.assertNotIn(
                'www/luci-static/resources/mu300/charge.js',
                report['files'],
            )
            self.assertNotIn(
                'usr/share/rpcd/acl.d/luci-app-nx-charge.json',
                report['files'],
            )
            self.assertFalse(
                (root / 'usr/share/rpcd/acl.d/luci-app-nx-charge.json').exists()
            )
            self.assertEqual(
                upstream_acl.read_bytes(), UPSTREAM_ACL.read_bytes()
            )
            self.assertEqual(
                upstream_view.read_bytes(), UPSTREAM_VIEW.read_bytes()
            )
            for relative, (data, _mode) in ITEMS.items():
                self.assertEqual((root / relative).read_bytes(), data, relative)
            for name in ('S85e5-charge', 'K10e5-charge'):
                link = root / 'etc/rc.d' / name
                self.assertTrue(link.is_symlink(), name)
                self.assertEqual(os.readlink(link), '../init.d/e5-charge')


class GeneratedPythonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = load_e5_charge(
            UPSTREAM_E5_CHARGE.read_bytes(), profile=''
        )
        cls.non_nx = load_e5_charge(GENERATED_E5_CHARGE, profile='')
        cls.nx = load_e5_charge(GENERATED_E5_CHARGE, profile='nx302j\n')

    def test_other_profiles_keep_upstream_methods_and_dispatch(self):
        self.assertEqual(self.non_nx.METHODS, UPSTREAM_METHODS)
        self.assertEqual(
            run_rpcd(self.non_nx, ['list']),
            UPSTREAM_METHODS,
        )
        calls_upstream = []
        calls_generated = []
        with tempfile.TemporaryDirectory() as temporary:
            prepare_upstream_environment(
                self.upstream,
                Path(temporary) / 'upstream.lock',
                calls_upstream,
            )
            prepare_upstream_environment(
                self.non_nx,
                Path(temporary) / 'generated.lock',
                calls_generated,
            )

            cases = [
                ('get', {}),
                ('configure', {
                    'enabled': '1',
                    'start': '65',
                    'stop': '85',
                    'power_on': '0',
                }),
                ('configure', {'enabled': 1, 'start': 70, 'stop': 80}),
                ('full_once', {}),
            ]
            for method, data in cases:
                with self.subTest(method=method, data=data):
                    calls_upstream.clear()
                    calls_generated.clear()
                    upstream_result = self.upstream.dispatch(method, data)
                    generated_result = self.non_nx.dispatch(method, data)
                    self.assertEqual(generated_result, upstream_result)
                    self.assertEqual(calls_generated, calls_upstream)
                    for argv, _kwargs in calls_generated:
                        self.assertNotIn(
                            '/usr/libexec/e5-charge-cli.uc', argv
                        )

            for method, data, error in (
                ('configure', {'enabled': 2, 'start': 70, 'stop': 80},
                 'charge_invalid'),
                ('configure', {'enabled': 1, 'start': 80, 'stop': 80},
                 'charge_threshold_order'),
                ('unknown', {}, 'charge_invalid'),
            ):
                with self.subTest(method=method, data=data):
                    with self.assertRaisesRegex(ValueError, '^' + error + '$'):
                        self.upstream.dispatch(method, data)
                    with self.assertRaisesRegex(ValueError, '^' + error + '$'):
                        self.non_nx.dispatch(method, data)

    def test_nx_methods_extend_upstream_through_rpcd_shim(self):
        self.assertEqual(self.nx.METHODS, NX_METHODS)
        self.assertEqual(run_rpcd(self.nx, ['list']), NX_METHODS)

    def test_nx_get_is_unlocked_fixed_argv_and_preserves_all_fields(self):
        state = full_charge_state()
        result, calls = dispatch_with_run(
            self.nx,
            'get',
            {'ignored': True},
            stdout=json.dumps(state),
        )
        assert_fixed_cli_call(self, calls, UCODE_GET)
        self.assertEqual(result, state)
        self.assertEqual(NX_FIELDS, set(result))

    def test_nx_configure_validates_and_canonicalizes_fixed_argv(self):
        response = {'ok': True, 'enabled': True, 'start': 65, 'stop': 85,
                    'power_on': False, 'extra': 'preserved'}
        cases = [
            (
                {
                    'enabled': '1', 'start': '65', 'stop': '85',
                    'power_on': '0', 'future': {'ignored': True},
                },
                ['configure', '1', '65', '85', '0'],
            ),
            (
                {'enabled': 1, 'start': 70, 'stop': 80, 'power_on': 0},
                ['configure', '1', '70', '80', '0'],
            ),
        ]
        for payload, tail in cases:
            with self.subTest(payload=payload):
                result, calls = dispatch_with_run(
                    self.nx,
                    'configure',
                    payload,
                    stdout=json.dumps(response),
                )
                assert_fixed_cli_call(
                    self, calls, CLI_PREFIX + tail, reload=True
                )
                self.assertEqual(result, response)

    def test_nx_configure_omits_absent_null_and_empty_power_on(self):
        for extra in ({}, {'power_on': None}, {'power_on': ''}):
            payload = {'enabled': 1, 'start': 70, 'stop': 80, **extra}
            with self.subTest(extra=extra):
                _result, calls = dispatch_with_run(
                    self.nx, 'configure', payload, stdout='{"ok":true}'
                )
                assert_fixed_cli_call(
                    self,
                    calls,
                    CLI_PREFIX + ['configure', '1', '70', '80'],
                    reload=True,
                )

    def test_nx_invalid_parameters_never_start_a_process(self):
        cases = [
            ({'enabled': 1, 'start': 70}, 'charge_invalid'),
            ({'enabled': 1, 'start': 70, 'stop': 80, 'power_on': True},
             'charge_invalid'),
            ({'enabled': True, 'start': 70, 'stop': 80}, 'charge_invalid'),
            ({'enabled': 1.0, 'start': 70, 'stop': 80}, 'charge_invalid'),
            ({'enabled': 1, 'start': 70.0, 'stop': 80},
             'charge_invalid'),
            ({'enabled': '1', 'start': '+70', 'stop': 80},
             'charge_invalid'),
            ({'enabled': '1', 'start': '70 ', 'stop': 80},
             'charge_invalid'),
            ({'enabled': '1', 'start': '70;reboot', 'stop': 80},
             'charge_invalid'),
            ({'enabled': '1', 'start': '$(id)', 'stop': 80},
             'charge_invalid'),
            ({'enabled': '2', 'start': 70, 'stop': 80}, 'charge_invalid'),
            ({'enabled': 1, 'start': 19, 'stop': 80}, 'charge_invalid'),
            ({'enabled': 1, 'start': 70, 'stop': 49}, 'charge_invalid'),
            ({'enabled': 1, 'start': 70, 'stop': 101}, 'charge_invalid'),
            ({'enabled': 1, 'start': 70, 'stop': 80, 'power_on': 2},
             'charge_invalid'),
            ({'enabled': 1, 'start': 80, 'stop': 80},
             'charge_threshold_order'),
            ({'enabled': 1, 'start': 85, 'stop': 80},
             'charge_threshold_order'),
            ([], 'charge_invalid'),
        ]
        for payload, error in cases:
            with self.subTest(payload=payload):
                with mock.patch.object(self.nx.subprocess, 'run') as run:
                    with self.assertRaisesRegex(
                        ValueError, '^' + error + '$'
                    ):
                        self.nx.dispatch('configure', payload)
                    run.assert_not_called()

    def test_nx_write_methods_use_the_same_lock_and_method_name(self):
        for method in ('full_once', 'pause', 'resume'):
            with self.subTest(method=method):
                result, calls = dispatch_with_run(
                    self.nx,
                    method,
                    {'extra': 1},
                    stdout='{"ok":true,"field":"kept"}',
                )
                assert_fixed_cli_call(
                    self, calls, CLI_PREFIX + [method], reload=True
                )
                self.assertEqual(result, {'ok': True, 'field': 'kept'})

    def test_core_json_error_and_fields_are_preserved(self):
        core = {
            'ok': False,
            'error': 'charge_apply_failed',
            'saved': True,
            'start': 65,
            'stop': 85,
            'power_on': False,
            'nx_gate': True,
            'pending': True,
        }
        result, calls = dispatch_with_run(
            self.nx,
            'configure',
            {'enabled': 1, 'start': 65, 'stop': 85},
            stdout=json.dumps(core),
        )
        assert_fixed_cli_call(
            self,
            calls,
            CLI_PREFIX + ['configure', '1', '65', '85'],
        )
        self.assertEqual(result, core)

    def test_nx_reload_failure_is_reported_after_saved_write(self):
        def fake_run(args, **kwargs):
            if args == CLI_PREFIX + ['full_once']:
                return subprocess.CompletedProcess(
                    args, 0, '{"ok":true,"full_once":true}', ''
                )
            return subprocess.CompletedProcess(args, 1, '', 'restart failed')

        with mock.patch.object(
            self.nx.subprocess, 'run', side_effect=fake_run
        ) as run:
            result = self.nx.dispatch('full_once', {})
        self.assertEqual(result, {
            'ok': False,
            'saved': True,
            'error': 'charge_reload_failed',
        })
        self.assertEqual(run.call_count, 2)

    def test_nx_reload_os_error_is_reported_after_saved_write(self):
        def fake_run(args, **kwargs):
            if args == CLI_PREFIX + ['pause']:
                return subprocess.CompletedProcess(
                    args, 0, '{"ok":true}', ''
                )
            raise OSError('service hook missing')

        with mock.patch.object(
            self.nx.subprocess, 'run', side_effect=fake_run
        ):
            result = self.nx.dispatch('pause', {})
        self.assertEqual(result, {
            'ok': False,
            'saved': True,
            'error': 'charge_reload_failed',
        })

    def test_cli_errors_map_to_busy_invalid_threshold_and_unavailable(self):
        self.assertEqual(
            rpc_with_run(
                self.nx, 'pause', '{}', stdout='', returncode=1
            ),
            {'ok': False, 'error': 'charge_busy'},
        )
        self.assertEqual(
            rpc_with_run(
                self.nx,
                'configure',
                json.dumps({'enabled': 1, 'start': 70, 'stop': 80}),
                stdout='',
                returncode=1,
            ),
            {'ok': False, 'error': 'charge_busy'},
        )
        self.assertEqual(
            rpc_with_run(
                self.nx, 'get', '{}', stdout='', returncode=1
            ),
            {'ok': False, 'error': 'charge_unavailable'},
        )
        for code in (0, 127):
            with self.subTest(code=code):
                self.assertEqual(
                    rpc_with_run(
                        self.nx,
                        'full_once',
                        '{}',
                        stdout='',
                        returncode=code,
                    ),
                    {'ok': False, 'error': 'charge_unavailable'},
                )
        for output in ('not-json', '[]', 'null', '"text"', '1', '   '):
            with self.subTest(output=output):
                self.assertEqual(
                    rpc_with_run(
                        self.nx, 'get', '{}', stdout=output, returncode=0
                    ),
                    {'ok': False, 'error': 'charge_unavailable'},
                )
        self.assertEqual(
            rpc_with_run(
                self.nx,
                'configure',
                json.dumps({'enabled': 2, 'start': 70, 'stop': 80}),
            ),
            {'ok': False, 'error': 'charge_invalid'},
        )
        self.assertEqual(
            rpc_with_run(
                self.nx,
                'configure',
                json.dumps({'enabled': 1, 'start': 80, 'stop': 80}),
            ),
            {'ok': False, 'error': 'charge_threshold_order'},
        )
        self.assertEqual(
            rpc_with_run(self.nx, 'unknown', '{}'),
            {'ok': False, 'error': 'charge_invalid'},
        )
        self.assertEqual(
            rpc_with_run(self.nx, 'get', '[]'),
            {'ok': False, 'error': 'charge_invalid'},
        )
        for error in (
            OSError('ucode missing'),
            subprocess.TimeoutExpired(['ucode'], 8),
        ):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(
                    rpc_with_run(
                        self.nx, 'get', '{}', error=error
                    ),
                    {'ok': False, 'error': 'charge_unavailable'},
                )

    def test_cli_invocation_has_no_shell_path(self):
        source = GENERATED_E5_CHARGE.decode('utf-8')
        for forbidden in (
            'shell=True',
            'os.system',
            'os.popen',
            'subprocess.Popen',
            'create_subprocess_shell',
        ):
            self.assertNotIn(forbidden, source)
        result, calls = dispatch_with_run(
            self.nx,
            'configure',
            {'enabled': '1', 'start': '70', 'stop': '80'},
            stdout='{"ok":true}',
        )
        self.assertEqual(result, {'ok': True})
        assert_fixed_cli_call(
            self,
            calls,
            CLI_PREFIX + ['configure', '1', '70', '80'],
            reload=True,
        )

    def test_nx_rpc_result_round_trips_the_policy_cli_output(self):
        captured = []

        def fake_run(args, **kwargs):
            captured.append(args)
            return subprocess.CompletedProcess(
                args, 0, '{"ok":true}', ''
            )

        with mock.patch.object(
            self.nx.subprocess, 'run', side_effect=fake_run
        ):
            self.nx.dispatch(
                'configure',
                {'enabled': 1, 'start': 65, 'stop': 85, 'power_on': 0},
            )
        self.assertEqual(len(captured), 2)
        argv = captured[0]
        self.assertEqual(captured[1], ['/etc/init.d/e5-charge', 'reload'])
        self.assertEqual(argv[:len(CLI_PREFIX)], CLI_PREFIX)
        policy_argv = argv[len(CLI_PREFIX):]
        policy_result = run_policy(policy_argv, RAW_POLICY)
        self.assertIs(policy_result['result']['ok'], True)
        self.assertEqual(
            policy_result['result']['start'],
            65,
        )

        result, calls = dispatch_with_run(
            self.nx,
            'configure',
            {'enabled': 1, 'start': 65, 'stop': 85, 'power_on': 0},
            stdout=policy_result['output'],
        )
        self.assertEqual(result, policy_result['result'])
        assert_fixed_cli_call(
            self,
            calls,
            CLI_PREFIX + ['configure', '1', '65', '85', '0'],
            reload=True,
        )


def run_policy(argv, policy, **kwargs):
    if not NODE:
        raise AssertionError('node is required for policy tests')
    runtime = policy + b'\n' + ITEMS[STAGE['CLI_PATH']][0]
    env = {
        'E5_CHARGE_DEVICE': 'nx302j',
        'E5_CHARGE_STATE': policy_harness.STATE,
    }
    env.update(kwargs.pop('env', {}))
    scenario = {
        'source': runtime.decode('utf8'),
        'argv': argv,
        'files': policy_harness.make_files() if 'files' not in kwargs
        else kwargs.pop('files'),
        'config': policy_harness.make_config() if 'config' not in kwargs
        else kwargs.pop('config'),
        'controlPath': policy_harness.CHG + '/charge_type',
        'controlReplies': kwargs.pop('control_replies', []),
        'accessPaths': kwargs.pop('access_paths', []),
        'env': env,
        'glob': kwargs.pop('glob', []),
    }
    if kwargs:
        raise TypeError('unexpected scenario fields: ' + ', '.join(kwargs))
    process = subprocess.run(
        [NODE, '-e', policy_harness.NODE_HARNESS],
        input=json.dumps(scenario, ensure_ascii=False).encode('utf8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if process.returncode:
        raise AssertionError(process.stderr.decode('utf8', errors='replace'))
    run = json.loads(process.stdout.decode('utf8'))
    run['result'] = json.loads(run['output'])
    return run


def run_external_full_once_tick(policy):
    """Commit UCI outside a live controller, then run one daemon tick."""
    if not NODE:
        raise AssertionError('node is required for policy tests')
    runtime = policy.decode('utf8') + """

const cached_client = controller();
const external = uci.cursor();
external.set('e5-charge', 'main', 'full_once', '1');
external.commit('e5-charge');
print(sprintf('%J\\n', cached_client.tick()));
"""
    files = policy_harness.make_files(**{
        policy_harness.BAT + '/capacity': '99\n',
        policy_harness.CHG + '/status': 'Not charging\n',
        policy_harness.CHG + '/charge_type': 'N/A\n',
        policy_harness.STATE: json.dumps({
            'owned': True,
            'stopped': True,
            'reason': 'limit',
            'pending': False,
            'since': None,
            'last': 99,
        }),
    })
    scenario = {
        'source': runtime,
        'argv': [],
        'files': files,
        'config': policy_harness.make_config(
            enabled=1, start=70, stop=80, paused=0, full_once=0
        ),
        'controlPath': policy_harness.CHG + '/charge_type',
        'controlReplies': [],
        'accessPaths': [],
        'env': {
            'E5_CHARGE_DEVICE': 'nx302j',
            'E5_CHARGE_STATE': policy_harness.STATE,
        },
        'glob': [],
    }
    process = subprocess.run(
        [NODE, '-e', policy_harness.NODE_HARNESS],
        input=json.dumps(scenario, ensure_ascii=False).encode('utf8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if process.returncode:
        raise AssertionError(process.stderr.decode('utf8', errors='replace'))
    run = json.loads(process.stdout.decode('utf8'))
    run['result'] = json.loads(run['output'])
    return run


class PolicyCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.policy = ITEMS[STAGE['CORE_PATH']][0]

    def test_get_returns_unavailable_snapshot_without_fake_readings(self):
        files = policy_harness.make_files()
        files.pop(policy_harness.CHG + '/charge_type')
        patched = run_policy(['get'], self.policy, files=files)
        state = patched['result']
        self.assertIs(state['ok'], True)
        self.assertIs(state['supported'], True)
        self.assertIs(state['available'], False)
        self.assertIsNone(state['capacity'])
        self.assertIsNone(state['current_ma'])
        self.assertEqual(state['status'], '')
        self.assertEqual(state['start'], 70)
        self.assertEqual(state['stop'], 80)

    def test_get_keeps_upstream_fields_and_nx_extensions(self):
        state = run_policy(['get'], self.policy)['result']
        self.assertTrue(NX_FIELDS <= set(state))
        self.assertEqual(state['capacity'], 80)
        self.assertEqual(state['current_ma'], 500)
        self.assertEqual(state['status'], 'Charging')
        self.assertIs(state['online'], True)
        self.assertEqual(state['nx_gate'], True)
        self.assertEqual(state['charge_type'], 'Fast')

    def test_overfull_fuel_gauge_values_are_clamped_to_100(self):
        for raw in ('101', '102'):
            with self.subTest(raw=raw):
                files = policy_harness.make_files(
                    **{
                        policy_harness.BAT + '/capacity': raw + '\n',
                        policy_harness.CHG + '/status': 'Full\n',
                        policy_harness.CHG + '/charge_type': 'N/A\n',
                    }
                )
                state = run_policy(['get'], self.policy, files=files)['result']
                self.assertTrue(state['available'])
                self.assertEqual(state['capacity'], 100)
                self.assertEqual(state['status'], 'Full')
                self.assertEqual(state['charge_type'], 'N/A')

    def test_unavailable_get_works_while_mutations_remain_blocked(self):
        files = policy_harness.make_files()
        files.pop(policy_harness.CHG + '/charge_type')
        self.assertIs(
            run_policy(['get'], self.policy, files=files)['result']['ok'],
            True,
        )
        for argv in (
            ['configure', '1', '70', '80'],
            ['set', 'full_once', '1'],
            ['set', 'paused', '1'],
        ):
            result = run_policy(argv, self.policy, files=files)['result']
            self.assertIs(result['ok'], False)
            self.assertEqual(result['error'], 'charge_unavailable')

    def test_configure_power_on_omitted_or_unchanged_preserves_nx_gate(self):
        config = policy_harness.make_config(
            enabled=1, start=70, stop=80, power_on=0, nx_gate=1
        )
        for argv in (
            ['configure', '1', '70', '80'],
            ['configure', '1', '70', '80', '0'],
        ):
            run = run_policy(
                argv,
                self.policy,
                config=json.loads(json.dumps(config)),
            )
            self.assertIs(run['result']['ok'], True)
            self.assertEqual(
                run['config']['e5-charge']['main']['power_on'], '0'
            )
            self.assertEqual(
                run['config']['e5-charge']['main']['nx_gate'], '1'
            )

    def test_configure_power_on_change_maps_to_nx_gate_when_available(self):
        run = run_policy(
            ['configure', '0', '70', '80', '1'],
            self.policy,
            access_paths=['/etc/rc.d/S08nx-charge-mode'],
        )
        state = run['result']
        self.assertIs(state['ok'], True)
        self.assertIs(state['power_on'], True)
        self.assertIs(state['nx_gate'], True)
        main = run['config']['e5-charge']['main']
        self.assertEqual((main['power_on'], main['nx_gate']), ('1', '1'))

    def test_configure_power_on_change_fails_closed_without_boot_gate(self):
        config = policy_harness.make_config()
        run = run_policy(
            ['configure', '0', '70', '80', '1'],
            self.policy,
            config=config,
        )
        self.assertEqual(run['result'], {
            'ok': False,
            'error': 'charge_unavailable',
            'saved': False,
        })
        self.assertEqual(run['config'], config)
        self.assertEqual(run['controlWrites'], [])

    def test_rejected_thresholds_and_power_on_do_not_change_config(self):
        for argv, error in (
            (['configure', '1', '80', '80'], 'charge_threshold_order'),
            (['configure', '1', '85', '80'], 'charge_threshold_order'),
            (['configure', '2', '70', '80'], 'charge_invalid'),
            (['configure', '1', '19', '80'], 'charge_invalid'),
            (['configure', '1', '70', '101'], 'charge_invalid'),
            (['configure', '1', '70', '80', '2'], 'charge_invalid'),
        ):
            config = policy_harness.make_config()
            run = run_policy(argv, self.policy, config=config)
            self.assertEqual(run['result']['error'], error)
            self.assertEqual(run['config'], config)
            self.assertEqual(run['controlWrites'], [])

    def test_existing_pause_resume_and_full_once_semantics_remain(self):
        paused = run_policy(
            ['set', 'paused', '1'],
            self.policy,
            config=policy_harness.make_config(enabled=1),
        )
        self.assertIs(paused['result']['paused'], True)
        self.assertEqual(
            paused['config']['e5-charge']['main']['paused'], '1'
        )
        resumed = run_policy(
            ['set', 'paused', '0'],
            self.policy,
            config=policy_harness.make_config(enabled=1, paused=1),
        )
        self.assertIs(resumed['result']['paused'], False)
        once = run_policy(
            ['set', 'full_once', '1'],
            self.policy,
            config=policy_harness.make_config(enabled=1, paused=1),
        )
        self.assertIs(once['result']['full_once'], True)
        self.assertIs(once['result']['paused'], False)
        main = once['config']['e5-charge']['main']
        self.assertEqual((main['full_once'], main['paused']), ('1', '0'))

    def test_live_controller_reads_external_full_once_commit_on_next_tick(self):
        run = run_external_full_once_tick(self.policy)
        state = run['result']
        self.assertIs(state['ok'], True)
        self.assertIs(state['full_once'], True)
        self.assertIs(state['stopped'], False)
        self.assertEqual(state['charge_type'], 'Fast')
        self.assertEqual(run['controlWrites'], ['Fast'])
        self.assertEqual(
            run['config']['e5-charge']['main']['full_once'], '1'
        )

    def test_apply_failure_after_commit_keeps_saved_true(self):
        files = policy_harness.make_files(**{
            policy_harness.BAT + '/capacity': '80\n',
            policy_harness.CHG + '/charge_type': 'Fast\n',
        })
        config = policy_harness.make_config(enabled=0)
        run = run_policy(
            ['configure', '1', '70', '80'],
            self.policy,
            files=files,
            config=config,
            control_replies=['Fast'],
        )
        self.assertEqual(run['result'], {
            'ok': False,
            'error': 'charge_apply_failed',
            'saved': True,
        })
        self.assertEqual(
            run['config']['e5-charge']['main']['enabled'], '1'
        )
        self.assertEqual(run['controlWrites'], ['N/A'])

    def test_policy_get_output_round_trips_through_generated_rpc(self):
        backend = run_policy(['get'], self.policy)
        nx = load_e5_charge(
            GENERATED_E5_CHARGE, profile='nx302j\n'
        )
        result = rpc_with_run(
            nx,
            'get',
            '{}',
            stdout=backend['output'],
        )
        self.assertEqual(result, backend['result'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
