#!/usr/bin/env python3
"""Offline tests for the single native NX302J e5-charge backend."""
import ast
import hashlib
import json
import re
import runpy
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
WORKSPACE = HERE.parents[3]
NATIVE_DIR = WORKSPACE / 'tools' / 'nx-display'
if str(NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(NATIVE_DIR))

import build_native_ui
import test_nx_charge_main as policy_harness

STAGE = {
    name: value for name, value in
    runpy.run_path(str(HERE / 'stage.py')).items()
}
RAW_POLICY = build_native_ui.charge_policy()
ITEMS = STAGE['files'](RAW_POLICY)

NODE = shutil.which('node')

HELPER_HARNESS = r"""
'use strict';
const vm = require('vm');
const scenario = JSON.parse(require('fs').readFileSync(0, 'utf8'));
let source = scenario.source.replace(/^#![^\n]*\n/, '');
const outputs = [];
const commands = [];
function valueType(value) {
  if (value === null || value === undefined) return 'null';
  if (typeof value === 'object' && value.__ucode_double__ === true) return 'double';
  if (typeof value === 'boolean') return 'bool';
  if (typeof value === 'number') return Number.isInteger(value) ? 'int' : 'double';
  if (typeof value === 'string') return 'string';
  if (Array.isArray(value)) return 'array';
  if (typeof value === 'object') return 'object';
  return typeof value;
}
const sandbox = {
  ARGV: scenario.argv,
  die(message) { throw new Error(String(message)); },
  type: valueType,
  int(value) { return parseInt(String(value), 10); },
  json(text) {
    // JSON.parse merges 1 and 1.0. Mark decimal/exponent tokens to preserve
    // ucode's separate int/double result before running the helper.
    let marked = '', inString = false, escaped = false;
    for (let i = 0; i < text.length;) {
      const ch = text[i];
      if (inString) {
        marked += ch;
        if (escaped) escaped = false;
        else if (ch === '\\') escaped = true;
        else if (ch === '"') inString = false;
        i++;
        continue;
      }
      if (ch === '"') {
        inString = true;
        marked += ch;
        i++;
        continue;
      }
      if (ch === '-' || (ch >= '0' && ch <= '9')) {
        let j = i + 1;
        while (j < text.length && /[0-9eE+.\-]/.test(text[j])) j++;
        const token = text.slice(i, j);
        marked += /[.eE]/.test(token)
          ? '{"__ucode_double__":true,"value":' + token + '}'
          : token;
        i = j;
        continue;
      }
      marked += ch;
      i++;
    }
    return JSON.parse(marked);
  },
  exists(object, key) {
    return object !== null && typeof object === 'object' &&
      Object.prototype.hasOwnProperty.call(object, key);
  },
  match(value, pattern) { return String(value).match(pattern); },
  sprintf(format, ...args) {
    if (format !== '%J\n') throw new Error('unsupported sprintf');
    return JSON.stringify(args[0]) + '\n';
  },
  print(text) { outputs.push(String(text)); }
};
const fs = {
  stdin: { read() { return scenario.stdin || ''; } },
  popen(command) {
    commands.push(String(command));
    if (scenario.popen_null) return null;
    return {
      read() { return scenario.output || ''; },
      close() { return scenario.code === undefined ? 0 : scenario.code; }
    };
  }
};
const factory = vm.runInNewContext(
  '(function(require, ARGV){' + source + '\n})',
  sandbox,
  { filename: 'generated-charge-rpc.uc' }
);
factory(name => {
  if (name === 'fs') return fs;
  throw new Error('unexpected module ' + name);
}, scenario.argv);
process.stdout.write(JSON.stringify({
  outputs,
  commands,
  response: outputs.length ? JSON.parse(outputs.join('')) : null
}));
"""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def methods_from_script(script):
    match = re.search(r'^const methods = (.+);$', script, re.MULTILINE)
    if not match:
        raise AssertionError('methods declaration missing')
    return json.loads(match.group(1))


def upstream_e5_methods():
    source = (E5_ROOT / 'openwrt/luci-app-t551m/root/usr/lib/e5/e5_charge.py').read_text(
        encoding='utf8'
    )
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'METHODS':
                    return ast.literal_eval(node.value)
    raise AssertionError('upstream e5 METHODS not found')


def run_helper(name, argv, stdin='', *, output='', code=0, popen_null=False):
    if not NODE:
        raise AssertionError('node is required for helper tests')
    source = ITEMS['usr/libexec/rpcd/' + name][0].decode('utf8')
    scenario = {
        'source': source,
        'argv': argv,
        'stdin': stdin,
        'output': output,
        'code': code,
        'popen_null': popen_null,
    }
    proc = subprocess.run(
        [NODE, '-e', HELPER_HARNESS],
        input=json.dumps(scenario, ensure_ascii=False).encode('utf8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode:
        raise AssertionError(proc.stderr.decode('utf8', errors='replace'))
    return json.loads(proc.stdout.decode('utf8'))


def run_policy(argv, policy, **kwargs):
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
    proc = subprocess.run(
        [NODE, '-e', policy_harness.NODE_HARNESS],
        input=json.dumps(scenario, ensure_ascii=False).encode('utf8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode:
        raise AssertionError(proc.stderr.decode('utf8', errors='replace'))
    run = json.loads(proc.stdout.decode('utf8'))
    run['result'] = json.loads(run['output'])
    return run


class UpstreamContractTests(unittest.TestCase):
    def test_single_native_backend_and_legacy_object_alias(self):
        acl = json.loads(ITEMS[STAGE['ACL_PATH']][0])['luci-app-nx-charge']
        self.assertEqual(acl['read']['ubus'], {
            'e5-charge': ['get'],
            'mu300-charge': ['get'],
        })
        self.assertEqual(acl['write']['ubus'], {
            'e5-charge': ['configure', 'full_once', 'pause', 'resume'],
            'mu300-charge': ['configure', 'full_once', 'pause', 'resume'],
        })
        self.assertEqual(
            ITEMS['usr/libexec/rpcd/e5-charge'],
            ITEMS['usr/libexec/rpcd/mu300-charge'],
        )
        self.assertEqual(
            ITEMS['usr/libexec/e5-charge-cli.uc'],
            ITEMS['opt/nx-e5/nx-charge.uc'],
        )
        self.assertEqual(
            ITEMS['usr/libexec/e5-charge-core.uc'][0],
            RAW_POLICY,
        )
        policy = ITEMS['usr/libexec/e5-charge-core.uc'][0].decode('utf8')
        self.assertIn("PKG = 'e5-charge'", policy)
        self.assertIn("export function controller(", policy)
        self.assertNotIn("PKG = 'mu300-charge'", policy)
        self.assertNotIn("/etc/config/mu300-charge", policy)
        cli = ITEMS['usr/libexec/e5-charge-cli.uc'][0].decode('utf8')
        self.assertIn(
            "import { controller } from '/usr/libexec/e5-charge-core.uc';",
            cli,
        )
        self.assertNotIn("export ", cli)
        self.assertNotIn("function applyCharge(", cli)
        self.assertNotIn("PKG = 'e5-charge'", cli)

    def test_rpc_method_lists_are_one_alias_contract(self):
        e5_script = ITEMS['usr/libexec/rpcd/e5-charge'][0].decode('utf8')
        mu_script = ITEMS['usr/libexec/rpcd/mu300-charge'][0].decode('utf8')
        upstream = upstream_e5_methods()
        self.assertEqual(set(upstream), {'get', 'configure', 'full_once'})
        self.assertEqual(methods_from_script(e5_script), {
            **upstream, 'pause': {}, 'resume': {},
        })
        self.assertEqual(methods_from_script(mu_script), {
            **upstream, 'pause': {}, 'resume': {},
        })
        self.assertEqual(methods_from_script(mu_script), {
            'get': {},
            'configure': {'enabled': '', 'start': '', 'stop': '', 'power_on': ''},
            'full_once': {},
            'pause': {},
            'resume': {},
        })
        self.assertIn("const CLI = '/usr/libexec/e5-charge-cli.uc';", e5_script)
        self.assertIn("const LOCK = '/run/e5-charge.lock';", e5_script)
        self.assertNotIn('mu300-charge.lock', e5_script)
        self.assertNotIn('nx-charge.uc', e5_script)

    def test_existing_targets_modes_and_web_view_are_preserved(self):
        self.assertTrue({
            'www/luci-static/resources/mu300/charge.js',
            'usr/libexec/e5-charge-core.uc',
            'usr/libexec/e5-charge-cli.uc',
            'usr/libexec/e5-charge',
            'opt/nx-e5/nx-charge.uc',
            'etc/init.d/e5-charge',
            'usr/share/rpcd/acl.d/luci-app-nx-charge.json',
            'usr/libexec/rpcd/e5-charge',
            'usr/libexec/rpcd/mu300-charge',
        } <= set(ITEMS))
        for name, data in ITEMS.items():
            expected_mode = 0o755 if (
                name.startswith('usr/libexec/rpcd/')
                or name in ('usr/libexec/e5-charge', 'etc/init.d/e5-charge')
            ) else 0o644
            self.assertEqual(data[1], expected_mode, name)
        view = 'www/luci-static/resources/mu300/charge.js'
        view_text = ITEMS[view][0].decode('utf8')
        self.assertIn("object:'e5-charge'", view_text)
        self.assertNotIn("object:'mu300-charge'", view_text)
        self.assertIn(
            "'enabled','power_on','start','stop','save','once','pause'",
            view_text,
        )
        self.assertIn("q('pause').onclick", view_text)
        init = ITEMS['etc/init.d/e5-charge'][0].decode('utf8')
        self.assertIn('procd_set_param command /usr/libexec/e5-charge', init)
        wrapper = ITEMS['usr/libexec/e5-charge'][0].decode('utf8')
        self.assertIn("from './e5-charge-core.uc'", wrapper)

    def test_generation_is_deterministic_without_second_policy(self):
        self.assertEqual(ITEMS, STAGE['files'](RAW_POLICY))
        self.assertIn(b"export function controller(", RAW_POLICY)
        self.assertEqual(RAW_POLICY.count(b"function applyCharge("), 1)
        self.assertNotIn(b"function apply(c)", RAW_POLICY)
        self.assertNotIn(b"OLD_CONFIGURE", RAW_POLICY)
        self.assertNotIn(b"if (length(ARGV)", RAW_POLICY)
        cli = ITEMS['usr/libexec/e5-charge-cli.uc'][0]
        self.assertNotIn(b"function applyCharge(", cli)
        self.assertNotIn(b"function apply(c)", cli)


class HelperCompatibilityTests(unittest.TestCase):
    def test_list_is_identical_to_upstream_schema(self):
        for name in ('e5-charge', 'mu300-charge'):
            run = run_helper(name, ['list'])
            self.assertEqual(run['commands'], [])
            self.assertEqual(run['response'], methods_from_script(
                ITEMS['usr/libexec/rpcd/' + name][0].decode('utf8')
            ))

    def test_get_has_no_writer_lock_and_ignores_extra_arguments(self):
        backend = {'ok': True, 'available': True, 'capacity': 80, 'start': 70, 'stop': 80}
        for name in ('e5-charge', 'mu300-charge'):
            run = run_helper(
                name, ['call', 'get'],
                json.dumps({'unused': True, 'slot': 1}),
                output=json.dumps(backend),
            )
            self.assertEqual(run['commands'], ['/usr/bin/ucode /usr/libexec/e5-charge-cli.uc get'])
            self.assertNotIn('flock', run['commands'][0])
            self.assertEqual(run['response'], backend)
            self.assertIsInstance(run['response']['ok'], bool)

    def test_configure_canonicalizes_order_and_ignores_unknown_fields(self):
        backend = {'ok': True, 'enabled': True, 'start': 65, 'stop': 85, 'power_on': False}
        for name in ('e5-charge', 'mu300-charge'):
            run = run_helper(
                name, ['call', 'configure'],
                json.dumps({
                    'extra': {'future': 'ignored'},
                    'stop': 85,
                    'start': '65',
                    'enabled': '1',
                    'power_on': '0',
                }),
                output=json.dumps(backend),
            )
            self.assertEqual(run['commands'], [
                '/usr/bin/flock -n /run/e5-charge.lock /usr/bin/ucode '
                '/usr/libexec/e5-charge-cli.uc configure 1 65 85 0'
            ])
            self.assertEqual(run['response'], backend)

    def test_optional_power_on_is_omitted_when_absent_null_or_empty(self):
        for name in ('e5-charge', 'mu300-charge'):
            for extra in ({}, {'power_on': None}, {'power_on': ''}):
                payload = {'enabled': 1, 'start': 70, 'stop': 80, **extra}
                run = run_helper(
                    name, ['call', 'configure'], json.dumps(payload),
                    output='{"ok":true}',
                )
                self.assertEqual(run['commands'], [
                    '/usr/bin/flock -n /run/e5-charge.lock /usr/bin/ucode '
                    '/usr/libexec/e5-charge-cli.uc configure 1 70 80'
                ])

    def test_write_actions_map_to_existing_policy_commands(self):
        cases = [
            ('full_once', 'set full_once 1'),
            ('pause', 'set paused 1'),
            ('resume', 'set paused 0'),
        ]
        for action, command in cases:
            for name in ('e5-charge', 'mu300-charge'):
                run = run_helper(
                    name, ['call', action], '{"extra":1}', output='{"ok":true}',
                )
                self.assertEqual(run['commands'], [
                    '/usr/bin/flock -n /run/e5-charge.lock /usr/bin/ucode '
                    '/usr/libexec/e5-charge-cli.uc ' + command
                ])

    def test_invalid_params_never_spawn_policy(self):
        cases = [
            ({'enabled': 1, 'start': 70}, 'charge_invalid'),
            ({'enabled': True, 'start': 70, 'stop': 80}, 'charge_invalid'),
            ({'enabled': 1.0, 'start': 70, 'stop': 80}, 'charge_invalid'),
            ({'enabled': '1', 'start': 70.0, 'stop': 80}, 'charge_invalid'),
            ({'enabled': '1', 'start': '+70', 'stop': 80}, 'charge_invalid'),
            ({'enabled': '1', 'start': '70 ', 'stop': 80}, 'charge_invalid'),
            ({'enabled': '2', 'start': 70, 'stop': 80}, 'charge_invalid'),
            ({'enabled': '1', 'start': 19, 'stop': 80}, 'charge_invalid'),
            ({'enabled': '1', 'start': 70, 'stop': 49}, 'charge_invalid'),
            ({'enabled': '1', 'start': 70, 'stop': 101}, 'charge_invalid'),
            ({'enabled': '1', 'start': '70;reboot', 'stop': 80}, 'charge_invalid'),
            ({'enabled': '1', 'start': 70, 'stop': 80, 'power_on': True}, 'charge_invalid'),
            ({'enabled': '1', 'start': 70, 'stop': 80, 'power_on': 2}, 'charge_invalid'),
            ({'enabled': '1', 'start': 80, 'stop': 80}, 'charge_threshold_order'),
            ({'enabled': '1', 'start': 85, 'stop': 80}, 'charge_threshold_order'),
        ]
        for name in ('e5-charge', 'mu300-charge'):
            for payload, error in cases:
                with self.subTest(name=name, payload=payload):
                    run = run_helper(name, ['call', 'configure'], json.dumps(payload))
                    self.assertEqual(run['commands'], [])
                    self.assertEqual(run['response'], {'ok': False, 'error': error})

    def test_malformed_json_non_objects_and_unknown_calls_are_invalid(self):
        for stdin in ('{', '[]', 'null', '"text"', '1'):
            run = run_helper('e5-charge', ['call', 'get'], stdin)
            self.assertEqual(run['commands'], [])
            self.assertEqual(run['response'], {'ok': False, 'error': 'charge_invalid'})
        for argv in (['call'], ['call', 'status'], ['call', 'unknown'], ['other', 'get']):
            run = run_helper('e5-charge', argv, '{}')
            self.assertEqual(run['commands'], [])
            self.assertEqual(run['response'], {'ok': False, 'error': 'charge_invalid'})

    def test_spawn_and_output_failures_map_to_upstream_error_codes(self):
        run = run_helper('e5-charge', ['call', 'get'], '{}', popen_null=True)
        self.assertEqual(run['response'], {'ok': False, 'error': 'charge_unavailable'})
        run = run_helper('mu300-charge', ['call', 'pause'], '{}', code=1)
        self.assertEqual(run['response'], {'ok': False, 'error': 'charge_busy'})
        run = run_helper('mu300-charge', ['call', 'pause'], '{}', code=127)
        self.assertEqual(run['response'], {'ok': False, 'error': 'charge_unavailable'})
        for code in (0, 1):
            run = run_helper('e5-charge', ['call', 'get'], '{}', code=code)
            self.assertEqual(run['response'], {'ok': False, 'error': 'charge_unavailable'})
        for output in ('not-json', '[]', 'null'):
            run = run_helper('mu300-charge', ['call', 'get'], '{}', output=output)
            self.assertEqual(run['response'], {'ok': False, 'error': 'charge_unavailable'})
        backend = {'ok': False, 'saved': True, 'error': 'charge_apply_failed'}
        run = run_helper('e5-charge', ['call', 'full_once'], '{}', output=json.dumps(backend))
        self.assertEqual(run['response'], backend)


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
        upstream_e5 = {
            'ok', 'available', 'capacity', 'current_ma', 'status', 'online',
            'stopped', 'enabled', 'power_on', 'start', 'stop', 'full_once',
        }
        upstream_mu = upstream_e5 | {'supported', 'paused', 'reason', 'pending'}
        self.assertTrue(upstream_e5 <= set(state))
        self.assertTrue(upstream_mu <= set(state))
        self.assertEqual(state['capacity'], 80)
        self.assertEqual(state['current_ma'], 500)
        self.assertEqual(state['status'], 'Charging')
        self.assertIs(state['online'], True)
        self.assertEqual(state['nx_gate'], True)
        self.assertEqual(state['charge_type'], 'Fast')

    def test_unavailable_get_works_while_mutations_remain_blocked(self):
        files = policy_harness.make_files()
        files.pop(policy_harness.CHG + '/charge_type')
        self.assertIs(run_policy(['get'], self.policy, files=files)['result']['ok'], True)
        for argv in (
            ['configure', '1', '70', '80'],
            ['set', 'full_once', '1'],
            ['set', 'paused', '1'],
        ):
            result = run_policy(argv, self.policy, files=files)['result']
            self.assertIs(result['ok'], False)
            self.assertEqual(result['error'], 'charge_unavailable')

    def test_configure_power_on_omitted_or_unchanged_preserves_nx_gate(self):
        config = policy_harness.make_config(enabled=1, start=70, stop=80, power_on=0, nx_gate=1)
        for argv in (
            ['configure', '1', '70', '80'],
            ['configure', '1', '70', '80', '0'],
        ):
            run = run_policy(argv, self.policy, config=json.loads(json.dumps(config)))
            self.assertIs(run['result']['ok'], True)
            self.assertEqual(run['config']['e5-charge']['main']['power_on'], '0')
            self.assertEqual(run['config']['e5-charge']['main']['nx_gate'], '1')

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
            'ok': False, 'error': 'charge_unavailable', 'saved': False,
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
            ['set', 'paused', '1'], self.policy, config=policy_harness.make_config(enabled=1)
        )
        self.assertIs(paused['result']['paused'], True)
        self.assertEqual(paused['config']['e5-charge']['main']['paused'], '1')
        resumed = run_policy(
            ['set', 'paused', '0'], self.policy,
            config=policy_harness.make_config(enabled=1, paused=1),
        )
        self.assertIs(resumed['result']['paused'], False)
        once = run_policy(
            ['set', 'full_once', '1'], self.policy,
            config=policy_harness.make_config(enabled=1, paused=1),
        )
        self.assertIs(once['result']['full_once'], True)
        self.assertIs(once['result']['paused'], False)
        main = once['config']['e5-charge']['main']
        self.assertEqual((main['full_once'], main['paused']), ('1', '0'))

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
            'ok': False, 'error': 'charge_apply_failed', 'saved': True,
        })
        self.assertEqual(run['config']['e5-charge']['main']['enabled'], '1')
        self.assertEqual(run['controlWrites'], ['N/A'])

    def test_helper_command_executes_against_patched_policy_end_to_end(self):
        helper = run_helper(
            'mu300-charge',
            ['call', 'configure'],
            json.dumps({
                'enabled': '1', 'start': '65', 'stop': '85',
                'power_on': '0', 'future_field': 'ignored',
            }),
            output='{"ok":true}',
        )
        prefix = (
            '/usr/bin/flock -n /run/e5-charge.lock /usr/bin/ucode '
            '/usr/libexec/e5-charge-cli.uc '
        )
        self.assertTrue(helper['commands'][0].startswith(prefix))
        argv = helper['commands'][0][len(prefix):].split()
        run = run_policy(argv, self.policy)
        state = run['result']
        self.assertIs(state['ok'], True)
        self.assertEqual((state['start'], state['stop']), (65, 85))
        main = run['config']['e5-charge']['main']
        self.assertEqual((main['start'], main['stop']), ('65', '85'))

    def test_policy_get_output_parses_through_rpc_helper(self):
        backend = run_policy(['get'], self.policy)
        helper = run_helper('e5-charge', ['call', 'get'], '{}', output=backend['output'])
        self.assertEqual(helper['response'], backend['result'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
