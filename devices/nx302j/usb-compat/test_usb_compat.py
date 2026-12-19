#!/usr/bin/env python3
"""Offline tests for the NX302J USB role RPC compatibility increment."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from pathlib import PurePosixPath
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
WORKSPACE = HERE.parents[3]
GENERATOR = HERE / 'generate.py'
HELPER_TEMPLATE = HERE / 'usb-compat.uc'
MU300_DASH_SOURCE = (
    WORKSPACE
    / 'mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/rpcd/mu300dash'
)
E5_DASH_SOURCE = (
    E5_ROOT
    / 'openwrt/luci-app-t551m/root/usr/libexec/rpcd/mu300dash'
)
DASH_COMPAT = HERE.parent / 'dash-compat/patch-mu300dash.py'
ARCHIVE_ROOT = WORKSPACE / 'artifacts/logs/c13v3-session6-1217'
NODE = shutil.which('node')

HELPER_SOURCE = HELPER_TEMPLATE.read_text(encoding='utf-8').replace('\r\n', '\n')

POLICY_PATH = (
    '/sys/bus/platform/devices/'
    '64400000.spi:pmic@0:typec@380/usb_role_policy'
)
PMIC_DIR = POLICY_PATH.rsplit('/', 1)[0]
UDC = '25100000.dwc3'
GADGET_UDC = '/sys/kernel/config/usb_gadget/linux/UDC'
UDC_DIR = '/sys/class/udc/' + UDC
ROLE_PATH = '/sys/class/usb_role/25100000.dwc3-role-switch/role'

E5_FIELDS = {
    'ok', 'role', 'usb_link', 'policy', 'role_auto', 'host_supported',
    'role_supported', 'net_mode', 'net_scope', 'net_auto', 'net_available',
    'net_current', 'net_supported', 'net_boot', 'lan_auto', 'pending',
    'requested_role', 'last_error',
}
LEGACY_FIELDS = {
    'force_role_supported', 'role_override', 'role_target', 'role_pending',
    'role_error', 'net_next', 'net_policy_error',
}
COMPAT_FIELDS = {
    'role_backend', 'role_control', 'role_probe_error', 'role_contract',
}


def load_generator():
    return runpy.run_path(str(GENERATOR))


def baseline_state() -> dict:
    return {
        'ok': 1,
        'role': 'unavailable',
        'role_auto': 0,
        'host_supported': 0,
        'force_role_supported': 0,
        'role_override': '',
        'role_target': '',
        'role_pending': 0,
        'role_error': 0,
        'net_mode': 'ncm',
        'net_scope': 'permanent',
        'net_auto': 0,
        'net_available': 1,
        'net_current': 'ncm',
        'net_next': 'ncm',
        'net_policy_error': 0,
        'lan_auto': 0,
        'usb_link': {'state': 'unavailable', 'links': []},
    }


def parent_paths(files: dict[str, str]) -> list[str]:
    paths = set(files)
    for name in files:
        current = PurePosixPath(name)
        while str(current) not in ('/', ''):
            paths.add(current.as_posix())
            current = current.parent
    return sorted(paths)


NODE_HARNESS = r"""
'use strict';
const vm = require('node:vm');
const scenario = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const has = (object, key) =>
  Object.prototype.hasOwnProperty.call(object, key);
const source = String(scenario.source || '').replace(/^#![^\n]*\n/, '');
const files = scenario.files || {};
const paths = scenario.paths || Object.keys(files);
const realpaths = scenario.realpaths || {};
const access = scenario.access || {};
const modes = scenario.modes || {};
const writeOutcomes = scenario.writeOutcomes || {};
const reads = [];
const globs = [];
const popens = [];
const accesses = [];
const stats = [];
const writes = [];
const outputs = [];
function existsPath(path) {
  return has(files, path) || paths.indexOf(path) >= 0;
}
function isFile(path) {
  return has(files, path);
}
const getenv = name => {
  const env = scenario.env || {};
  return has(env, name) ? String(env[name]) : '';
};
function defaultRealpath(path) {
  if (!existsPath(path)) return null;
  if (path.indexOf('/sys/bus/platform/devices/') === 0)
    return path.replace(
      /^\/sys\/bus\/platform\/devices\//,
      '/sys/devices/platform/'
    );
  if (path.indexOf('/sys/class/usb_role/') === 0)
    return path.replace(
      /^\/sys\/class\/usb_role\//,
      '/sys/devices/platform/usb_role/'
    );
  return existsPath(path) ? path : null;
}
function effectiveMode(path) {
  if (has(modes, String(path))) return Number(modes[String(path)]);
  return isFile(path) ? 0o644 : 0o755;
}
function accessAllowed(path, mode) {
  if (!existsPath(path)) return false;
  if (has(access, path)) {
    const value = access[path];
    if (typeof value === 'boolean') return value;
    return Array.isArray(value) && value.indexOf(mode) >= 0;
  }
  return false;
}
function nextWriteOutcome(path) {
  if (!has(writeOutcomes, path) || !writeOutcomes[path].length) return 'ok';
  return String(writeOutcomes[path].shift());
}
const fsMock = {
  stdin: {
    read() { return scenario.stdin || ''; }
  },
  readfile(path) {
    reads.push(path);
    return has(files, path) ? files[path] : null;
  },
  stat(path) {
    stats.push(path);
    if (!existsPath(path)) return null;
    return {mode: effectiveMode(path), type: isFile(path) ? 'file' : 'dir'};
  },
  writefile(path, data) {
    const outcome = nextWriteOutcome(path);
    const writable = existsPath(path) &&
      ((effectiveMode(path) & 0o222) !== 0) &&
      accessAllowed(path, 'w');
    const entry = {
      path,
      data: String(data),
      outcome,
      allowed: writable,
      returned: null
    };
    writes.push(entry);
    if (!writable) return null;
    try {
      if (outcome === 'fail') return null;
      if (outcome === 'throw') throw new Error('simulated write failure');
      if (outcome === 'ignore') {
        entry.returned = String(data).length;
        return entry.returned;
      }
      if (outcome === 'wrong') {
        files[path] = 'none\n';
        entry.returned = String(data).length;
        return entry.returned;
      }
      if (outcome === 'corrupt') {
        files[path] = String(data) + 'garbage\n';
        entry.returned = String(data).length;
        return entry.returned;
      }
      if (outcome === 'mutate_then_fail') {
        files[path] = String(data);
        return null;
      }
      files[path] = String(data);
      entry.returned = String(data).length;
      return entry.returned;
    }
    catch (error) {
      if (outcome === 'throw') throw error;
      return null;
    }
  },
  glob(pattern) {
    globs.push(pattern);
    const escaped = pattern
      .replace(/[.+^${}()|[\]\\]/g, '\\$&')
      .replace(/\*/g, '[^/]*')
      .replace(/\?/g, '[^/]');
    const expression = new RegExp('^' + escaped + '$');
    return Array.from(new Set(paths.filter(path => expression.test(path)))).sort();
  },
  realpath(path) {
    if (has(realpaths, path)) return realpaths[path];
    return defaultRealpath(path);
  },
  access(path, mode) {
    accesses.push([path, String(mode || '')]);
    return accessAllowed(path, mode);
  },
  popen(command, mode) {
    popens.push([String(command), String(mode)]);
    if (scenario.popenNull) return null;
    return {
      read() { return scenario.popenOutput || ''; },
      close() { return 0; }
    };
  }
};
const trim = value => String(value == null ? '' : value).trim();
const split = (value, separator) => String(value).split(separator);
const match = (value, expression) => String(value).match(expression);
const replace = (value, expression, replacement) =>
  String(value).replace(expression, replacement);
const length = value => value == null ? 0 : value.length;
const index = (value, item) => value == null ? -1 : value.indexOf(item);
const push = (array, value) => { array.push(value); return array.length; };
const int = value => Number.parseInt(String(value), 10);
const json = text => JSON.parse(text);
const exists = (object, key) =>
  object != null && typeof object === 'object' && has(object, key);
const type = value => {
  if (value === null || value === undefined) return 'null';
  if (Array.isArray(value)) return 'array';
  if (typeof value === 'number') return Number.isInteger(value) ? 'int' : 'double';
  return typeof value;
};
const sprintf = (format, ...args) => {
  if (format !== '%J\n') throw new Error('unsupported sprintf: ' + format);
  return JSON.stringify(args[0]) + '\n';
};
const print = text => outputs.push(String(text));
const factory = vm.runInNewContext(
  '(function(require, ARGV){' + source + '\n})',
  {ARGV: scenario.argv || [], trim, split, match, replace, length, index, push,
   int, json, exists, type, sprintf, print, getenv},
  {filename: 'usb-compat.uc'}
);
factory(name => {
  if (name === 'fs') return fsMock;
  throw new Error('unexpected module ' + name);
}, scenario.argv || []);
if (!outputs.length) throw new Error('helper produced no JSON');
const response = JSON.parse(outputs.join(''));
process.stdout.write(JSON.stringify({
  response,
  reads,
  globs,
  popens,
  accesses,
  stats,
  writes,
  finalFiles: files
}));
"""


def run_helper(
    baseline: dict | str | None = None,
    *,
    files: dict[str, str] | None = None,
    popen_output: str = '',
    popen_null: bool = False,
    extra_paths: list[str] | None = None,
    realpaths: dict[str, str] | None = None,
    writable_paths: list[str] | None = None,
    modes: dict[str, int] | None = None,
    write_outcomes: dict[str, list[str]] | None = None,
    env: dict[str, str] | None = None,
    argv: list[str] | None = None,
) -> dict:
    if not NODE:
        raise unittest.SkipTest('Node.js is required for the ucode harness')
    if baseline is None:
        stdin = json.dumps(baseline_state())
    elif isinstance(baseline, str):
        stdin = baseline
    else:
        stdin = json.dumps(baseline)
    files = files or {}
    paths = parent_paths(files)
    if extra_paths:
        paths = sorted(set(paths) | set(extra_paths))
    payload = {
        'source': HELPER_SOURCE,
        'stdin': stdin,
        'files': files,
        'paths': paths,
        'realpaths': realpaths or {},
        'access': {path: True for path in (writable_paths or [])},
        'modes': modes or {},
        'writeOutcomes': write_outcomes or {},
        'env': env or {},
        'popenOutput': popen_output,
        'popenNull': popen_null,
        'argv': argv or [],
    }
    result = subprocess.run(
        [NODE, '-e', NODE_HARNESS],
        input=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
        check=False,
    )
    if result.returncode:
        raise AssertionError(result.stderr.decode('utf-8', errors='replace'))
    return json.loads(result.stdout.decode('utf-8'))


def pmic_files(role: str = 'device', policy: str = 'auto') -> dict[str, str]:
    return {
        POLICY_PATH: policy + '\n',
        PMIC_DIR + '/usb_role': role + '\n',
        GADGET_UDC: UDC + '\n',
        UDC_DIR + '/state': 'configured\n',
        UDC_DIR + '/current_speed': 'high-speed\n',
        UDC_DIR + '/maximum_speed': 'super-speed\n',
    }


ALL_NET_CONFIG = (
    'CONFIG_USB_CONFIGFS=y\n'
    'CONFIG_USB_CONFIGFS_NCM=y\n'
    'CONFIG_USB_CONFIGFS_ECM=y\n'
    'CONFIG_USB_CONFIGFS_RNDIS=y\n'
    'CONFIG_USB_CONFIGFS_ACM=y\n'
)


def write_file(root: Path, relative: str, data: bytes | str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding='utf-8', newline='\n')
    else:
        path.write_bytes(data)
    return path


def snapshot(root: Path) -> dict[str, tuple]:
    result = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ('link', os.readlink(path))
        elif path.is_file():
            if os.name == 'nt':
                result[relative] = ('file', path.read_bytes())
            else:
                result[relative] = (
                    'file', path.read_bytes(), stat.S_IMODE(path.stat().st_mode)
                )
    return result


def make_root() -> Path:
    parent = Path(tempfile.mkdtemp(prefix='nx302j-usb-compat-'))
    root = parent / 'root'
    root.mkdir()
    write_file(root, 'etc/e5/device-profile', 'nx302j\n')
    dash = write_file(
        root,
        'usr/libexec/rpcd/mu300dash',
        MU300_DASH_SOURCE.read_bytes(),
    )
    if os.name != 'nt':
        dash.chmod(0o755)
    write_file(
        root,
        'etc/config/unisoc_modem',
        "config unisoc_modem 'usb'\n"
        "\toption net_mode 'ncm'\n"
        "\toption net_scope 'permanent'\n"
        "\toption lan_auto '0'\n",
    )
    write_file(root, 'etc/init.d/unicorn-user-service', '#!/bin/sh\nexit 0\n')
    write_file(root, 'usr/libexec/unisoc-modem/device-usb', 'existing-backend\n')
    return root


def absolute_targets(root: Path, report: dict) -> set[str]:
    return {
        (root / path).resolve().as_posix()
        for path in report.get('changed', []) + report.get('pending', [])
    }


class HelperSchemaTests(unittest.TestCase):
    def test_current_pmic_fixture_returns_complete_e5_schema_and_legacy_aliases(self):
        run = run_helper(
            files=pmic_files(),
            writable_paths=[POLICY_PATH],
            popen_output=ALL_NET_CONFIG,
        )
        state = run['response']
        self.assertEqual(E5_FIELDS | LEGACY_FIELDS, set(state) & (E5_FIELDS | LEGACY_FIELDS))
        self.assertTrue(COMPAT_FIELDS <= set(state))
        self.assertEqual(state['ok'], 1)
        self.assertEqual(state['role'], 'device')
        self.assertEqual(state['policy'], 'auto')
        self.assertEqual(state['role_supported'], ['auto', 'device', 'host'])
        self.assertEqual(state['host_supported'], 1)
        self.assertEqual(state['force_role_supported'], 0)
        self.assertEqual(state['role_override'], '')
        self.assertEqual(state['role_backend'], 'pmic-usb-role-policy')
        self.assertEqual(state['role_control'], POLICY_PATH)
        self.assertEqual(state['role_probe_error'], '')
        self.assertEqual(
            state['role_contract'],
            {
                'version': 1,
                'backend': 'pmic-usb-role-policy',
                'control': POLICY_PATH,
                'control_real':
                    '/sys/devices/platform/'
                    '64400000.spi:pmic@0:typec@380/usb_role_policy',
                'status': PMIC_DIR + '/usb_role',
                'supported': ['auto', 'device', 'host'],
                'roles': {'auto': 1, 'device': 1, 'host': 1},
                'boot_auto': 0,
                'ncm_priority': 1,
                'readback': 1,
                'rollback': 1,
                'error': '',
            },
        )
        self.assertEqual(state['net_current'], 'ncm')
        self.assertEqual(state['net_supported'], ['ncm', 'ecm', 'rndis'])
        self.assertEqual(state['net_available'], 1)
        self.assertEqual(state['net_mode'], 'ncm')
        self.assertEqual(state['net_scope'], 'permanent')
        self.assertEqual(state['net_next'], 'ncm')
        self.assertEqual(state['net_boot'], {'mode': 'ncm', 'error': ''})
        self.assertEqual(state['pending'], 0)
        self.assertEqual(state['requested_role'], '')
        self.assertEqual(state['last_error'], '')
        self.assertEqual(state['role_target'], '')
        self.assertEqual(state['role_pending'], 0)
        self.assertEqual(state['role_error'], 0)
        self.assertEqual(state['net_policy_error'], 0)
        self.assertEqual(state['lan_auto'], 0)
        self.assertEqual(
            state['usb_link'],
            {
                'state': 'connected',
                'links': [{'mbps': 480, 'speed': 'high-speed'}],
            },
        )
        self.assertEqual(
            run['popens'],
            [['gzip -dc /proc/config.gz 2>/dev/null', 'r']],
        )
        self.assertEqual(run['writes'], [])

    def test_policy_capability_requires_mode_bits_and_real_write_access(self):
        files = pmic_files()
        state = run_helper(
            files=files,
            writable_paths=[POLICY_PATH],
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], ['auto', 'device', 'host'])

        read_only = run_helper(
            files=files,
            popen_null=True,
        )['response']
        self.assertEqual(read_only['role_supported'], [])
        self.assertEqual(read_only['host_supported'], 0)
        self.assertEqual(read_only['role_backend'], 'unavailable')
        self.assertEqual(read_only['role_control'], '')
        self.assertIn('not writable', read_only['role_probe_error'])

        root_can_write_but_mode_is_read_only = run_helper(
            files=files,
            writable_paths=[POLICY_PATH],
            modes={POLICY_PATH: 0o444},
            popen_null=True,
        )['response']
        self.assertEqual(root_can_write_but_mode_is_read_only['role_supported'], [])
        self.assertEqual(root_can_write_but_mode_is_read_only['role_backend'], 'unavailable')

    def test_policy_pair_errors_are_explicit_and_never_fall_back(self):
        missing_status = pmic_files()
        del missing_status[PMIC_DIR + '/usb_role']
        missing_status[ROLE_PATH] = 'device\n'
        state = run_helper(
            files=missing_status,
            writable_paths=[POLICY_PATH, ROLE_PATH],
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], [])
        self.assertEqual(state['host_supported'], 0)
        self.assertIn('incomplete', state['role_probe_error'])

        unsafe_policy = pmic_files(policy='host-sink')
        state = run_helper(
            files=unsafe_policy,
            writable_paths=[POLICY_PATH],
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], [])
        self.assertIn('unsafe current value', state['role_probe_error'])

        unsafe_status = pmic_files(role='unavailable')
        state = run_helper(
            files=unsafe_status,
            writable_paths=[POLICY_PATH],
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], [])
        self.assertIn('usb_role has an unsafe current value', state['role_probe_error'])

        escaped = pmic_files()
        state = run_helper(
            files=escaped,
            writable_paths=[POLICY_PATH],
            realpaths={
                POLICY_PATH: '/tmp/not-sysfs/usb_role_policy',
                PMIC_DIR + '/usb_role': '/tmp/not-sysfs/usb_role',
            },
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], [])
        self.assertIn('escaped', state['role_probe_error'])

        wrong_device = pmic_files()
        non_typec_policy = '/sys/bus/platform/devices/other-device/usb_role_policy'
        wrong_device[non_typec_policy] = 'auto\n'
        wrong_device['/sys/bus/platform/devices/other-device/usb_role'] = 'device\n'
        wrong_device.pop(POLICY_PATH)
        wrong_device.pop(PMIC_DIR + '/usb_role')
        non_typec = run_helper(
            files=wrong_device,
            writable_paths=[non_typec_policy],
            popen_null=True,
        )['response']
        self.assertEqual(non_typec['role_supported'], [])
        self.assertIn('not on a Type-C device', non_typec['role_probe_error'])

        ambiguous = pmic_files()
        second = '/sys/bus/platform/devices/another:typec/usb_role_policy'
        ambiguous[second] = 'auto\n'
        ambiguous[second.rsplit('/', 1)[0] + '/usb_role'] = 'device\n'
        state = run_helper(
            files=ambiguous,
            writable_paths=[POLICY_PATH, second],
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], [])
        self.assertIn('ambiguous usb_role_policy', state['role_probe_error'])

    def test_standard_dwc3_role_backend_supports_device_and_host_only(self):
        files = {
            ROLE_PATH: 'device\n',
            GADGET_UDC: UDC + '\n',
            UDC_DIR + '/state': 'not-attached\n',
            UDC_DIR + '/current_speed': 'unknown\n',
        }
        run = run_helper(
            files=files,
            writable_paths=[ROLE_PATH],
            popen_null=True,
        )
        state = run['response']
        self.assertEqual(state['role_supported'], ['device', 'host'])
        self.assertEqual(state['host_supported'], 1)
        self.assertEqual(state['role_backend'], 'dwc3-usb-role')
        self.assertEqual(state['role_control'], ROLE_PATH)
        self.assertEqual(state['role_contract']['roles'], {
            'auto': 0, 'device': 1, 'host': 1,
        })

        read_only = run_helper(
            files=files,
            popen_null=True,
        )['response']
        self.assertEqual(read_only['role_supported'], [])
        self.assertEqual(read_only['role_backend'], 'unavailable')

        auto_value = dict(files)
        auto_value[ROLE_PATH] = 'auto\n'
        state = run_helper(
            files=auto_value,
            writable_paths=[ROLE_PATH],
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], [])

        ambiguous = dict(files)
        second = '/sys/class/usb_role/another.dwc3-role-switch/role'
        ambiguous[second] = 'device\n'
        state = run_helper(
            files=ambiguous,
            writable_paths=[ROLE_PATH, second],
            popen_null=True,
        )['response']
        self.assertEqual(state['role_supported'], [])
        self.assertIn('ambiguous usb_role', state['role_probe_error'])

        missing = run_helper(
            files=pmic_files(),
            writable_paths=[ROLE_PATH],
            popen_null=True,
        )['response']
        self.assertEqual(missing['role_supported'], [])

        observed_host = pmic_files(role='host')
        observed_host[ROLE_PATH] = 'device\n'
        host = run_helper(
            files=observed_host,
            writable_paths=[ROLE_PATH],
            popen_null=True,
        )['response']
        self.assertEqual(host['role'], 'host')
        self.assertEqual(host['role_supported'], [])
        self.assertEqual(host['host_supported'], 0)

        custom = '/tmp/nx302j-role-control'
        custom_files = pmic_files()
        custom_files[custom] = 'device\n'
        custom_state = run_helper(
            files=custom_files,
            writable_paths=[custom],
            env={'MU300_USB_ROLE_FILE': custom},
            popen_null=True,
        )['response']
        self.assertEqual(custom_state['role_supported'], [])

    def test_missing_pmic_and_upstream_host_claim_never_advertise_host(self):
        baseline = baseline_state()
        baseline.update(
            host_supported=1,
            force_role_supported=1,
            role_override='host',
            role_supported=['auto', 'device', 'host', 'host-sink'],
        )
        run = run_helper(
            baseline,
            files={
                GADGET_UDC: UDC + '\n',
                UDC_DIR + '/state': 'configured\n',
                UDC_DIR + '/current_speed': 'high-speed\n',
            },
            popen_null=True,
        )
        state = run['response']
        self.assertEqual(state['role'], 'none')
        self.assertEqual(state['policy'], 'auto')
        self.assertEqual(state['host_supported'], 0)
        self.assertEqual(state['force_role_supported'], 0)
        self.assertEqual(state['role_override'], '')
        self.assertEqual(state['role_supported'], [])
        self.assertEqual(state['net_supported'], ['ncm'])
        self.assertEqual(state['net_available'], 0)
        self.assertNotIn('host', state['role_supported'])
        self.assertNotIn('host-sink', state['role_supported'])
        self.assertNotEqual(state['role'], 'unavailable')

        observed_host = run_helper(
            baseline,
            files=pmic_files(role='host', policy='auto'),
            popen_null=True,
        )['response']
        self.assertEqual(observed_host['role'], 'host')
        self.assertEqual(observed_host['host_supported'], 0)
        self.assertEqual(observed_host['role_supported'], [])

    def test_kernel_modes_fall_back_to_current_and_speed_is_negotiated(self):
        files = pmic_files()
        files[UDC_DIR + '/current_speed'] = 'full-speed\n'
        partial_config = (
            'CONFIG_USB_CONFIGFS_NCM=y\n'
            'CONFIG_USB_CONFIGFS_ECM=y\n'
            'CONFIG_USB_CONFIGFS_RNDIS=m\n'
        )
        state = run_helper(files=files, popen_output=partial_config)['response']
        self.assertEqual(state['net_supported'], ['ncm', 'ecm'])
        self.assertEqual(
            state['usb_link'],
            {
                'state': 'connected',
                'links': [{'mbps': 12, 'speed': 'full-speed'}],
            },
        )

        files[UDC_DIR + '/current_speed'] = 'super-speed-plus\n'
        state = run_helper(files=files, popen_output=partial_config)['response']
        self.assertEqual(
            state['usb_link'],
            {
                'state': 'connected',
                'links': [{'mbps': None, 'speed': 'super-speed-plus'}],
            },
        )

        files[UDC_DIR + '/state'] = 'not-attached\n'
        state = run_helper(files=files, popen_output=partial_config)['response']
        self.assertEqual(state['usb_link'], {'state': 'disconnected', 'links': []})

        files[UDC_DIR + '/state'] = 'configured\n'
        files[UDC_DIR + '/current_speed'] = 'unknown\n'
        state = run_helper(files=files, popen_output=partial_config)['response']
        self.assertEqual(state['usb_link'], {'state': 'unavailable', 'links': []})

        no_config = run_helper(files=files, popen_null=True)['response']
        self.assertEqual(no_config['net_supported'], ['ncm'])
        self.assertEqual(no_config['net_available'], 0)

    def test_preserves_legacy_error_and_pending_fields(self):
        baseline = baseline_state()
        baseline.update(
            role_target='device',
            role_pending=1,
            role_error=1,
            net_next='rndis',
            net_policy_error=1,
        )
        state = run_helper(
            baseline,
            files=pmic_files(),
            popen_output=ALL_NET_CONFIG,
        )['response']
        self.assertEqual(state['role_target'], 'device')
        self.assertEqual(state['role_pending'], 1)
        self.assertEqual(state['role_error'], 1)
        self.assertEqual(state['pending'], 1)
        self.assertEqual(state['requested_role'], 'device')
        self.assertEqual(state['last_error'], 'USB role switch failed')
        self.assertEqual(state['net_next'], 'rndis')
        self.assertEqual(state['net_policy_error'], 1)
        self.assertEqual(state['net_boot']['mode'], 'rndis')
        self.assertTrue(state['net_boot']['error'])

        baseline = baseline_state()
        baseline['net_boot'] = {'mode': 'ecm', 'error': 'boot mismatch'}
        state = run_helper(
            baseline,
            files=pmic_files(),
            popen_output=ALL_NET_CONFIG,
        )['response']
        self.assertEqual(state['net_boot'], {'mode': 'ecm', 'error': 'boot mismatch'})

    def test_observed_host_link_requires_this_controller(self):
        files = pmic_files(role='host')
        files['/sys/bus/usb/devices/1-1/speed'] = '480\n'
        realpaths = {
            POLICY_PATH:
                '/sys/devices/platform/64400000.unrelated/usb_role_policy',
            '/sys/bus/usb/devices/usb1':
                '/sys/devices/platform/64400000.unrelated/usb1',
            '/sys/bus/usb/devices/1-1':
                '/sys/devices/platform/64400000.unrelated/usb1/1-1',
        }
        extra_paths = ['/sys/bus/usb/devices/usb1']

        observed = run_helper(
            files=files,
            popen_null=True,
            realpaths=realpaths,
            extra_paths=extra_paths,
        )['response']
        self.assertEqual(observed['role'], 'host')
        self.assertEqual(observed['host_supported'], 0)
        self.assertEqual(
            observed['usb_link'],
            {'state': 'connected', 'links': [{'mbps': 480}]},
        )

        unrelated = dict(realpaths)
        unrelated['/sys/bus/usb/devices/usb1'] = (
            '/sys/devices/platform/another-controller/usb1'
        )
        unrelated['/sys/bus/usb/devices/1-1'] = (
            '/sys/devices/platform/another-controller/usb1/1-1'
        )
        observed = run_helper(
            files=files,
            popen_null=True,
            realpaths=unrelated,
            extra_paths=extra_paths,
        )['response']
        self.assertEqual(observed['usb_link'], {'state': 'unavailable', 'links': []})

    def test_malformed_or_missing_backend_state_still_returns_safe_schema(self):
        for stdin in ('', '{', '[]', 'null'):
            with self.subTest(stdin=stdin):
                state = run_helper(
                    stdin,
                    files={},
                    popen_null=True,
                )['response']
                self.assertEqual(state['ok'], 1)
                self.assertEqual(state['role'], 'none')
                self.assertEqual(state['policy'], 'auto')
                self.assertEqual(state['host_supported'], 0)
                self.assertEqual(state['role_supported'], [])
                self.assertEqual(state['net_supported'], [])
                self.assertEqual(state['net_available'], 0)
                self.assertEqual(state['usb_link'], {'state': 'unavailable', 'links': []})

    def test_explicit_backend_failure_is_not_rewritten_as_success(self):
        baseline = baseline_state()
        baseline.update(ok=0, error='Cannot read USB state')
        state = run_helper(
            baseline,
            files=pmic_files(),
            popen_output=ALL_NET_CONFIG,
        )['response']
        self.assertEqual(state['ok'], 0)
        self.assertEqual(state['last_error'], 'Cannot read USB state')
        self.assertEqual(state['host_supported'], 0)
        self.assertEqual(state['role_supported'], [])

    def test_usb_get_does_not_write_and_spawns_only_fixed_kernel_config_probe(self):
        source = HELPER_SOURCE
        for forbidden in (
            'unlink', 'mkdir', 'rename', 'symlink', 'chmod', 'set-lan-auto',
            'uci ', 'service ', 'reload', 'restart', 'reboot', 'ioctl',
        ):
            self.assertNotIn(forbidden, source)
        self.assertEqual(source.count('fs.writefile('), 1)
        self.assertEqual(source.count('fs.popen('), 1)
        self.assertIn("'gzip -dc /proc/config.gz 2>/dev/null'", source)
        self.assertNotIn('maximum_speed', source.split('function linkState')[1])
        run = run_helper(
            files=pmic_files(),
            writable_paths=[POLICY_PATH],
            popen_output=ALL_NET_CONFIG,
        )
        self.assertEqual(
            run['popens'],
            [['gzip -dc /proc/config.gz 2>/dev/null', 'r']],
        )
        self.assertEqual(run['writes'], [])


class RoleContractTests(unittest.TestCase):
    @staticmethod
    def _protected_files(files: dict[str, str]) -> dict[str, str]:
        return {
            key: value
            for key, value in files.items()
            if key.startswith('/sys/kernel/config/')
            or key.startswith('/sys/class/udc/')
            or key == PMIC_DIR + '/usb_role'
        }

    def test_policy_writes_device_auto_and_host_with_readback(self):
        cases = (
            ('auto', 'device'),
            ('device', 'host'),
            ('host', 'auto'),
        )
        for previous, target in cases:
            with self.subTest(previous=previous, target=target):
                files = pmic_files(role='device', policy=previous)
                protected = self._protected_files(files)
                run = run_helper(
                    files=files,
                    writable_paths=[POLICY_PATH],
                    popen_null=True,
                    argv=['set-role', target, '0'],
                )
                response = run['response']
                self.assertEqual(response['ok'], 1, response)
                self.assertEqual(response['action'], 'role')
                self.assertEqual(response['role_backend'], 'pmic-usb-role-policy')
                self.assertEqual(response['role_control'], POLICY_PATH)
                self.assertEqual(response['requested_role'], target)
                self.assertEqual(response['previous_value'], previous)
                self.assertEqual(response['readback'], target)
                self.assertEqual(response['write_attempted'], 1)
                self.assertEqual(response['changed'], 1)
                self.assertEqual(response['rolled_back'], 0)
                self.assertEqual(response['rollback_failed'], 0)
                self.assertEqual(response['error'], '')
                self.assertEqual(run['writes'], [{
                    'path': POLICY_PATH,
                    'data': target + '\n',
                    'outcome': 'ok',
                    'allowed': True,
                    'returned': len(target) + 1,
                }])
                self.assertEqual(run['finalFiles'][POLICY_PATH], target + '\n')
                for path, value in protected.items():
                    self.assertEqual(run['finalFiles'][path], value)

    def test_same_role_is_a_verified_noop_and_never_writes(self):
        files = pmic_files(policy='device')
        run = run_helper(
            files=files,
            writable_paths=[POLICY_PATH],
            popen_null=True,
            argv=['set-role', 'device', '0'],
        )
        response = run['response']
        self.assertEqual(response['ok'], 1)
        self.assertEqual(response['changed'], 0)
        self.assertEqual(response['write_attempted'], 0)
        self.assertEqual(response['readback'], 'device')
        self.assertEqual(run['writes'], [])
        self.assertEqual(run['finalFiles'], files)

    def test_dangerous_and_malformed_values_are_rejected_before_writing(self):
        files = pmic_files(policy='device')
        invalid_values = (
            'host-sink',
            '',
            'AUTO',
            'Device',
            'host\n',
            ' host',
            'host ',
            'none',
            '../host',
            'host\x00',
        )
        for value in invalid_values:
            with self.subTest(value=repr(value)):
                run = run_helper(
                    files=files,
                    writable_paths=[POLICY_PATH],
                    popen_null=True,
                    argv=['set-role', value, '0'],
                )
                response = run['response']
                self.assertEqual(response['ok'], 0)
                self.assertEqual(response['error'], 'Invalid USB role')
                self.assertEqual(response['write_attempted'], 0)
                self.assertEqual(run['writes'], [])
                self.assertEqual(run['finalFiles'], files)

        boot_auto = run_helper(
            files=files,
            writable_paths=[POLICY_PATH],
            popen_null=True,
            argv=['set-role', 'host', '1'],
        )
        self.assertEqual(boot_auto['response']['ok'], 0)
        self.assertIn('Invalid boot-auto value', boot_auto['response']['error'])
        self.assertIn('USB NCM SSH', boot_auto['response']['error'])
        self.assertEqual(boot_auto['writes'], [])

        for auto in ('', '2', 'true', ' 0', '0\n'):
            with self.subTest(auto=repr(auto)):
                run = run_helper(
                    files=files,
                    writable_paths=[POLICY_PATH],
                    popen_null=True,
                    argv=['set-role', 'device', auto],
                )
                self.assertEqual(run['response']['ok'], 0)
                self.assertEqual(run['response']['error'], 'Invalid boot-auto value')
                self.assertEqual(run['writes'], [])

        extra = run_helper(
            files=files,
            writable_paths=[POLICY_PATH],
            popen_null=True,
            argv=['set-role', 'device', '0', 'extra'],
        )
        self.assertEqual(extra['response']['ok'], 0)
        self.assertEqual(extra['response']['error'], 'Invalid USB role request')
        self.assertEqual(extra['writes'], [])

        unknown = run_helper(
            files=files,
            writable_paths=[POLICY_PATH],
            popen_null=True,
            argv=['reload'],
        )
        self.assertEqual(unknown['response'], {
            'ok': 0, 'error': 'Invalid usb-compat action',
        })
        self.assertEqual(unknown['writes'], [])

    def test_unavailable_or_unsupported_backend_never_writes(self):
        read_only = run_helper(
            files=pmic_files(policy='device'),
            popen_null=True,
            argv=['set-role', 'host', '0'],
        )
        self.assertEqual(read_only['response']['ok'], 0)
        self.assertEqual(read_only['response']['error'], 'USB role control is unavailable')
        self.assertEqual(read_only['response']['role_backend'], 'unavailable')
        self.assertEqual(read_only['writes'], [])

        root_access_without_mode_bit = run_helper(
            files=pmic_files(policy='device'),
            writable_paths=[POLICY_PATH],
            modes={POLICY_PATH: 0o444},
            popen_null=True,
            argv=['set-role', 'host', '0'],
        )
        self.assertEqual(root_access_without_mode_bit['response']['ok'], 0)
        self.assertEqual(root_access_without_mode_bit['writes'], [])

        standard_files = {ROLE_PATH: 'device\n'}
        auto_rejected = run_helper(
            files=standard_files,
            writable_paths=[ROLE_PATH],
            popen_null=True,
            argv=['set-role', 'auto', '0'],
        )
        self.assertEqual(auto_rejected['response']['ok'], 0)
        self.assertEqual(auto_rejected['response']['error'], 'USB role is unavailable')
        self.assertEqual(auto_rejected['response']['role_backend'], 'dwc3-usb-role')
        self.assertEqual(auto_rejected['writes'], [])

        policy_read_only_does_not_fallback = run_helper(
            files={
                **pmic_files(policy='device'),
                ROLE_PATH: 'device\n',
            },
            writable_paths=[ROLE_PATH],
            popen_null=True,
            argv=['set-role', 'host', '0'],
        )
        self.assertEqual(policy_read_only_does_not_fallback['response']['ok'], 0)
        self.assertEqual(policy_read_only_does_not_fallback['response']['role_backend'], 'unavailable')
        self.assertEqual(policy_read_only_does_not_fallback['writes'], [])

    def test_write_failure_keeps_or_restores_previous_value(self):
        unchanged = run_helper(
            files=pmic_files(policy='auto'),
            writable_paths=[POLICY_PATH],
            popen_null=True,
            write_outcomes={POLICY_PATH: ['fail']},
            argv=['set-role', 'host', '0'],
        )
        self.assertEqual(unchanged['response']['ok'], 0)
        self.assertEqual(unchanged['response']['error'], 'USB role write failed')
        self.assertEqual(unchanged['response']['restored'], 1)
        self.assertEqual(unchanged['response']['rolled_back'], 0)
        self.assertEqual(unchanged['response']['rollback_failed'], 0)
        self.assertEqual(unchanged['response']['readback'], 'auto')
        self.assertEqual(unchanged['finalFiles'][POLICY_PATH], 'auto\n')
        self.assertEqual(len(unchanged['writes']), 1)

        mutated_then_failed = run_helper(
            files=pmic_files(policy='auto'),
            writable_paths=[POLICY_PATH],
            popen_null=True,
            write_outcomes={POLICY_PATH: ['mutate_then_fail', 'ok']},
            argv=['set-role', 'host', '0'],
        )
        response = mutated_then_failed['response']
        self.assertEqual(response['ok'], 0)
        self.assertEqual(response['error'], 'USB role write failed')
        self.assertEqual(response['restored'], 1)
        self.assertEqual(response['rolled_back'], 1)
        self.assertEqual(response['rollback_failed'], 0)
        self.assertEqual(response['readback'], 'auto')
        self.assertEqual(mutated_then_failed['finalFiles'][POLICY_PATH], 'auto\n')
        self.assertEqual(
            [write['data'] for write in mutated_then_failed['writes']],
            ['host\n', 'auto\n'],
        )

        ignored = run_helper(
            files=pmic_files(policy='auto'),
            writable_paths=[POLICY_PATH],
            popen_null=True,
            write_outcomes={POLICY_PATH: ['ignore']},
            argv=['set-role', 'host', '0'],
        )
        self.assertEqual(ignored['response']['ok'], 0)
        self.assertEqual(ignored['response']['error'], 'USB role readback mismatch')
        self.assertEqual(ignored['response']['readback'], 'auto')
        self.assertEqual(ignored['response']['restored'], 1)
        self.assertEqual(ignored['response']['rolled_back'], 0)
        self.assertEqual(ignored['response']['rollback_failed'], 0)
        self.assertEqual(ignored['finalFiles'][POLICY_PATH], 'auto\n')

    def test_readback_mismatch_rolls_back_and_reports_original_error(self):
        run = run_helper(
            files=pmic_files(policy='auto'),
            writable_paths=[POLICY_PATH],
            popen_null=True,
            write_outcomes={POLICY_PATH: ['wrong', 'ok']},
            argv=['set-role', 'host', '0'],
        )
        response = run['response']
        self.assertEqual(response['ok'], 0)
        self.assertEqual(response['error'], 'USB role readback mismatch')
        self.assertEqual(response['write_attempted'], 1)
        self.assertEqual(response['changed'], 0)
        self.assertEqual(response['restored'], 1)
        self.assertEqual(response['rolled_back'], 1)
        self.assertEqual(response['rollback_failed'], 0)
        self.assertEqual(response['readback'], 'auto')
        self.assertEqual(run['finalFiles'][POLICY_PATH], 'auto\n')
        self.assertEqual(
            [write['data'] for write in run['writes']],
            ['host\n', 'auto\n'],
        )
        self.assertEqual(run['popens'], [])

    def test_rollback_failure_is_reported_as_high_risk_state(self):
        run = run_helper(
            files=pmic_files(policy='auto'),
            writable_paths=[POLICY_PATH],
            popen_null=True,
            write_outcomes={POLICY_PATH: ['wrong', 'fail']},
            argv=['set-role', 'host', '0'],
        )
        response = run['response']
        self.assertEqual(response['ok'], 0)
        self.assertEqual(response['error'], 'USB role readback mismatch; rollback failed')
        self.assertEqual(response['restored'], 0)
        self.assertEqual(response['rolled_back'], 0)
        self.assertEqual(response['rollback_failed'], 1)
        self.assertEqual(response['readback'], 'none')
        self.assertEqual(run['finalFiles'][POLICY_PATH], 'none\n')
        self.assertEqual(
            [write['data'] for write in run['writes']],
            ['host\n', 'auto\n'],
        )

    def test_standard_dwc3_write_uses_the_same_readback_and_rollback_contract(self):
        files = {
            ROLE_PATH: 'device\n',
            GADGET_UDC: UDC + '\n',
            UDC_DIR + '/state': 'not-attached\n',
            UDC_DIR + '/current_speed': 'unknown\n',
        }
        run = run_helper(
            files=files,
            writable_paths=[ROLE_PATH],
            popen_null=True,
            write_outcomes={ROLE_PATH: ['wrong', 'ok']},
            argv=['set-role', 'host', '0'],
        )
        response = run['response']
        self.assertEqual(response['ok'], 0)
        self.assertEqual(response['role_backend'], 'dwc3-usb-role')
        self.assertEqual(response['error'], 'USB role readback mismatch')
        self.assertEqual(response['rolled_back'], 1)
        self.assertEqual(run['finalFiles'][ROLE_PATH], 'device\n')
        self.assertEqual(run['finalFiles'][GADGET_UDC], UDC + '\n')

        success = run_helper(
            files=files,
            writable_paths=[ROLE_PATH],
            popen_null=True,
            argv=['set-role', 'host', '0'],
        )
        self.assertEqual(success['response']['ok'], 1)
        self.assertEqual(success['response']['role_backend'], 'dwc3-usb-role')
        self.assertEqual(success['response']['readback'], 'host')
        self.assertEqual(success['finalFiles'][ROLE_PATH], 'host\n')
        self.assertEqual(success['finalFiles'][GADGET_UDC], UDC + '\n')

    def test_only_the_role_control_attribute_is_written(self):
        files = pmic_files(policy='auto')
        files['/sys/kernel/config/usb_gadget/linux/configs/c.1/f1'] = (
            '/sys/kernel/config/usb_gadget/linux/functions/ncm.usb0\n'
        )
        run = run_helper(
            files=files,
            writable_paths=[POLICY_PATH, GADGET_UDC],
            popen_null=True,
            argv=['set-role', 'device', '0'],
        )
        self.assertEqual(run['response']['ok'], 1)
        self.assertEqual([write['path'] for write in run['writes']], [POLICY_PATH])
        self.assertEqual(run['finalFiles'][GADGET_UDC], UDC + '\n')
        self.assertEqual(
            run['finalFiles']['/sys/kernel/config/usb_gadget/linux/configs/c.1/f1'],
            '/sys/kernel/config/usb_gadget/linux/functions/ncm.usb0\n',
        )


def posix_path(path: Path) -> str:
    value = path.resolve().as_posix()
    if os.name == 'nt':
        drive = value[0].lower()
        return '/' + drive + value[2:]
    return value


def find_posix_shell() -> str | None:
    candidates = [
        shutil.which('sh'),
        r'C:\Program Files\Git\usr\bin\sh.exe',
        r'C:\Program Files\Git\bin\bash.exe',
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.module = load_generator()
        self.root = make_root()
        self.addCleanup(shutil.rmtree, self.root.parent, True)

    def test_stage_is_minimal_idempotent_and_preserves_unrelated_files(self):
        dash = self.root / 'usr/libexec/rpcd/mu300dash'
        if os.name != 'nt':
            dash.chmod(0o750)
        original_bytes = dash.read_bytes()
        before = snapshot(self.root)

        changed = self.module['stage'](self.root)
        self.assertEqual(len(changed), 2)
        self.assertEqual(
            {Path(item).resolve() for item in changed},
            {
                dash.resolve(),
                (self.root / 'usr/libexec/unisoc-modem/usb-compat.uc').resolve(),
            },
        )

        patched = dash.read_text(encoding='utf-8')
        self.assertEqual(patched.count(self.module['MARKER']), 1)
        self.assertIn(self.module['USB_GET_FUNCTION'], patched)
        self.assertIn(self.module['NEW_USB_GET'], patched)
        self.assertIn(self.module['NEW_LAN_AUTO'], patched)
        self.assertNotIn(self.module['OLD_USB_GET'], patched)
        self.assertNotIn(self.module['OLD_LAN_AUTO'], patched)
        self.assertIn('m_usb_set_role() {', patched)
        self.assertIn(self.module['NEW_ROLE'], patched)
        self.assertNotIn(self.module['OLD_ROLE'], patched)
        self.assertNotIn(
            "role) run_m usb_set:role '\"$DASH/device-usb\" set-role \"$value\" \"$auto\"' ;;",
            patched,
        )
        self.assertIn(
            "net)  run_m usb_set:net  '\"$DASH/device-usb\" set-net \"$value\" \"$scope\" \"$auto\"' ;;",
            patched,
        )
        self.assertEqual(
            self.module['_base_preimage'](patched).encode('utf-8'),
            original_bytes.replace(b'\r\n', b'\n'),
        )

        helper = self.root / 'usr/libexec/unisoc-modem/usb-compat.uc'
        self.assertEqual(helper.read_bytes(), HELPER_TEMPLATE.read_bytes())
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(dash.stat().st_mode), 0o750)
            self.assertEqual(stat.S_IMODE(helper.stat().st_mode), 0o644)

        after = snapshot(self.root)
        managed = {
            'usr/libexec/rpcd/mu300dash',
            'usr/libexec/unisoc-modem/usb-compat.uc',
        }
        self.assertEqual(
            {key: value for key, value in before.items() if key not in managed},
            {key: value for key, value in after.items() if key not in managed},
        )

        self.assertEqual(self.module['stage'](self.root), ())
        self.assertEqual(snapshot(self.root), after)

    def test_v1_marked_script_migrates_to_v3_idempotently(self):
        raw = MU300_DASH_SOURCE.read_bytes()
        base_text = raw.decode('utf-8').replace('\r\n', '\n')
        v1_text = self.module['_replace_once'](
            base_text,
            self.module['RUN_M_AND_CASE'],
            self.module['LEGACY_RUN_M_WITH_HELPER'],
            'run_m and dispatch boundary',
        )
        v1_text = self.module['_replace_once'](
            v1_text,
            self.module['OLD_USB_GET'],
            self.module['NEW_USB_GET'],
            'usb_get dispatch',
        )
        v1_text = self.module['_replace_once'](
            v1_text,
            self.module['OLD_LAN_AUTO'],
            self.module['NEW_LAN_AUTO'],
            'usb_set LAN dispatch',
        )
        v1_bytes = v1_text.encode('utf-8')

        inspection = self.module['inspect_script'](v1_bytes)
        self.assertEqual(inspection['state'], 'patchable')
        self.assertTrue(inspection['legacy'])
        self.assertEqual(inspection['legacy_version'], 1)
        self.assertEqual(inspection['base'], 'mu300-linux-981ae59a')
        self.assertEqual(
            self.module['_base_preimage'](v1_text).encode('utf-8'),
            base_text.encode('utf-8'),
        )

        migrated, after = self.module['patch_script'](v1_bytes)
        self.assertEqual(after['state'], 'patched')
        self.assertEqual(migrated.count(self.module['MARKER'].encode()), 1)
        self.assertNotIn(self.module['LEGACY_MARKER'].encode(), migrated)
        self.assertIn(self.module['USB_GET_FUNCTION'].encode(), migrated)
        self.assertIn(self.module['NEW_ROLE'].encode(), migrated)
        again, _ = self.module['patch_script'](migrated)
        self.assertEqual(again, migrated)

    def test_v2_marked_script_migrates_to_v3_idempotently(self):
        raw = MU300_DASH_SOURCE.read_bytes()
        text = raw.decode('utf-8').replace('\r\n', '\n')
        text = self.module['_replace_once'](
            text,
            self.module['RUN_M_AND_CASE'],
            self.module['PREVIOUS_RUN_M_WITH_HELPER'],
            'V2 run_m and dispatch boundary',
        )
        text = self.module['_replace_once'](
            text,
            self.module['OLD_USB_GET'],
            self.module['NEW_USB_GET'],
            'V2 usb_get dispatch',
        )
        text = self.module['_replace_once'](
            text,
            self.module['OLD_LAN_AUTO'],
            self.module['NEW_LAN_AUTO'],
            'V2 usb_set LAN dispatch',
        )
        text = self.module['_replace_once'](
            text,
            self.module['OLD_ROLE'],
            self.module['NEW_ROLE'],
            'V2 usb_set role dispatch',
        )
        v2_bytes = text.encode('utf-8')

        inspection = self.module['inspect_script'](v2_bytes)
        self.assertEqual(inspection['state'], 'patchable')
        self.assertTrue(inspection['legacy'])
        self.assertEqual(inspection['legacy_version'], 2)
        self.assertEqual(
            self.module['_base_preimage'](text).encode('utf-8'),
            raw.replace(b'\r\n', b'\n'),
        )

        migrated, after = self.module['patch_script'](v2_bytes)
        self.assertEqual(after['state'], 'patched')
        self.assertEqual(after['legacy_version'], 3)
        self.assertEqual(migrated.count(self.module['MARKER'].encode()), 1)
        self.assertNotIn(self.module['PREVIOUS_MARKER'].encode(), migrated)
        self.assertIn(self.module['USB_GET_FUNCTION'].encode(), migrated)
        again, _ = self.module['patch_script'](migrated)
        self.assertEqual(again, migrated)

    def test_known_legacy_helper_is_replaced_atomically(self):
        legacy = HELPER_TEMPLATE.read_bytes().replace(
            b'NX302J_USB_COMPAT_V3',
            b'NX302J_USB_COMPAT_V1',
            1,
        ) + b'// legacy test helper\n'
        helper = write_file(
            self.root,
            'usr/libexec/unisoc-modem/usb-compat.uc',
            legacy,
        )
        legacy_hash = hashlib.sha256(
            legacy.replace(b'\r\n', b'\n')
        ).hexdigest()
        with mock.patch.dict(
            self.module['KNOWN_LEGACY_HELPER_SHA256'],
            {legacy_hash: 'legacy-test'},
            clear=False,
        ):
            changed = self.module['stage'](self.root)
        self.assertIn(helper.resolve(), {Path(item).resolve() for item in changed})
        self.assertEqual(helper.read_bytes(), HELPER_TEMPLATE.read_bytes())
        self.assertEqual(self.module['stage'](self.root), ())

    def test_generator_accepts_known_compatible_bases_and_rejects_unknown(self):
        raw = MU300_DASH_SOURCE.read_bytes()
        bases = [('mu300-linux-981ae59a', raw)]

        dash_compat = runpy.run_path(str(DASH_COMPAT))
        compatible_raw, _ = dash_compat['patch_bytes'](raw)
        bases.append(('mu300-linux-dash-compat-v2', compatible_raw))

        for archive_name, base_name in (
            ('wifi-sleep-a.tgz', 'nx302j-c13-wifi-sleep'),
            ('management-a.tar.gz', 'nx302j-c13-management'),
        ):
            archive = ARCHIVE_ROOT / archive_name
            if archive.is_file():
                with tarfile.open(archive, 'r:gz') as package:
                    bases.append((
                        base_name,
                        package.extractfile('usr/libexec/rpcd/mu300dash').read(),
                    ))

        for base_name, source in bases:
            with self.subTest(base=base_name):
                inspection = self.module['inspect_script'](source)
                self.assertEqual(inspection['base'], base_name)
                self.assertEqual(inspection['state'], 'patchable')
                patched, after = self.module['patch_script'](source)
                self.assertEqual(after['state'], 'patched')
                self.assertIn(self.module['NEW_USB_GET'].encode(), patched)
                self.assertEqual(
                    self.module['inspect_script'](patched)['state'], 'patched'
                )

        with self.assertRaises(self.module['GenerationError']):
            self.module['inspect_script'](raw.replace(b'#!/bin/sh', b'#!/bin/sh ', 1))

        e5_bytes = E5_DASH_SOURCE.read_bytes()
        with self.assertRaisesRegex(
            self.module['GenerationError'], 'e5-linux/changxing60'
        ):
            self.module['inspect_script'](e5_bytes)

        dash = self.root / 'usr/libexec/rpcd/mu300dash'
        dash.write_bytes(raw.replace(b'#!/bin/sh', b'#!/bin/sh ', 1))
        before = snapshot(self.root)
        with self.assertRaises(self.module['GenerationError']):
            self.module['stage'](self.root)
        self.assertEqual(snapshot(self.root), before)

    def test_crlf_source_is_accepted_and_emitted_as_lf(self):
        dash = self.root / 'usr/libexec/rpcd/mu300dash'
        dash.write_bytes(MU300_DASH_SOURCE.read_bytes().replace(b'\n', b'\r\n'))
        self.module['stage'](self.root)
        output = dash.read_bytes()
        self.assertNotIn(b'\r', output)
        self.assertIn(self.module['NEW_USB_GET'].encode(), output)

    def test_wrong_board_missing_files_and_unexpected_helper_are_rejected(self):
        write_file(self.root, 'etc/e5/device-profile', 'changxing60\n')
        before = snapshot(self.root)
        with self.assertRaisesRegex(self.module['GenerationError'], 'expected nx302j'):
            self.module['stage'](self.root)
        self.assertEqual(snapshot(self.root), before)

        write_file(self.root, 'etc/e5/device-profile', 'nx302j\n')
        helper = write_file(
            self.root,
            'usr/libexec/unisoc-modem/usb-compat.uc',
            'foreign helper\n',
        )
        before = snapshot(self.root)
        with self.assertRaisesRegex(self.module['GenerationError'], 'unexpected existing'):
            self.module['stage'](self.root)
        self.assertEqual(snapshot(self.root), before)
        helper.unlink()

        (self.root / 'usr/libexec/rpcd/mu300dash').unlink()
        with self.assertRaisesRegex(self.module['GenerationError'], 'missing mu300dash'):
            self.module['stage'](self.root)

    def test_symlink_targets_are_rejected(self):
        outside = Path(tempfile.mkdtemp(prefix='nx302j-usb-outside-'))
        self.addCleanup(shutil.rmtree, outside, True)
        external = write_file(outside, 'mu300dash', MU300_DASH_SOURCE.read_bytes())
        dash = self.root / 'usr/libexec/rpcd/mu300dash'
        dash.unlink()
        try:
            dash.symlink_to(external)
        except OSError as error:
            self.skipTest('symlink creation unavailable: ' + str(error))
        with self.assertRaisesRegex(self.module['GenerationError'], 'symlink'):
            self.module['stage'](self.root)
        self.assertFalse((self.root / 'usr/libexec/unisoc-modem/usb-compat.uc').exists())

    def test_check_never_writes_and_reports_pending_until_staged(self):
        before = snapshot(self.root)
        result = subprocess.run(
            [sys.executable, '-B', str(GENERATOR), '--root', str(self.root), '--check'],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report['ok'])
        self.assertEqual(len(report['pending']), 2)
        self.assertEqual(snapshot(self.root), before)

        result = subprocess.run(
            [sys.executable, '-B', str(GENERATOR), '--root', str(self.root)],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        staged = json.loads(result.stdout)
        self.assertTrue(staged['ok'])
        self.assertEqual(len(staged['changed']), 2)
        after_stage = snapshot(self.root)

        result = subprocess.run(
            [sys.executable, '-B', str(GENERATOR), '--root', str(self.root), '--check'],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        checked = json.loads(result.stdout)
        self.assertTrue(checked['ok'])
        self.assertEqual(checked['pending'], [])
        self.assertEqual(snapshot(self.root), after_stage)

    def test_atomic_write_failure_keeps_original_and_removes_temp(self):
        target = write_file(self.root, 'atomic-target', 'old\n')
        with mock.patch.object(
            self.module['os'], 'replace', side_effect=OSError('simulated failure')
        ):
            with self.assertRaises(OSError):
                self.module['_write_atomic'](target, b'new\n', 0o644)
        self.assertEqual(target.read_bytes(), b'old\n')
        self.assertEqual(
            list(target.parent.glob('.' + target.name + '.*.usb-compat.tmp')),
            [],
        )

    def test_patched_rpc_wiring_and_forwarding_use_only_stub_commands(self):
        shell = find_posix_shell()
        if not shell:
            self.skipTest('POSIX sh is required for the RPC wrapper test')
        self.module['stage'](self.root)
        dash = self.root / 'usr/libexec/rpcd/mu300dash'
        dash_dir = dash.parent
        shutil.copy2(
            self.root / 'usr/libexec/unisoc-modem/usb-compat.uc',
            dash_dir / 'usb-compat.uc',
        )
        fixture = self.root.parent / 'shell-fixture'
        stub_dir = fixture / 'bin'
        log_dir = fixture / 'dash-log'
        stub_dir.mkdir(parents=True)
        log_dir.mkdir(parents=True)
        baseline_file = fixture / 'baseline.json'
        call_log = fixture / 'calls.log'
        ucode_args = fixture / 'ucode-args.txt'
        ucode_stdin = fixture / 'ucode-stdin.txt'
        ucode_output = fixture / 'ucode-output.json'
        role_args = fixture / 'role-args.txt'
        role_output = fixture / 'role-output.json'
        role_output.write_text(
            json.dumps({'ok': 1, 'action': 'role'}),
            encoding='utf-8',
        )
        baseline_file.write_text(json.dumps(baseline_state()), encoding='utf-8')
        ucode_output.write_text(
            json.dumps({'ok': 1, 'role': 'device', 'host_supported': 0}),
            encoding='utf-8',
        )

        def stub(name: str, body: str) -> Path:
            path = stub_dir / name
            path.write_text('#!/bin/sh\n' + textwrap.dedent(body), encoding='utf-8',
                            newline='\n')
            if os.name != 'nt':
                path.chmod(0o755)
            return path

        stub('device-usb', '''
            printf '%s\\n' "$*" >> "$CALL_LOG"
            case "$1" in
                get) cat "$BASELINE_FILE" ;;
                set-lan-auto) printf '{"ok":1,"action":"lan-auto","value":"%s"}\\n' "$2" ;;
                set-role) printf '{"ok":1,"action":"role","value":"%s","auto":"%s"}\\n' "$2" "$3" ;;
                set-net) printf '{"ok":1,"action":"net"}\\n' ;;
                *) printf '{"ok":0,"error":"unexpected"}\\n'; exit 1 ;;
            esac
        ''')
        stub('jsonfilter', '''
            key=${2#@.}
            sed -n 's/.*"'"$key"'"[[:space:]]*:[[:space:]]*"\\([^"]*\\)".*/\\1/p'
        ''')
        stub('ucode', '''
            if [ "${2:-}" = "set-role" ]; then
                printf '%s\\n' "$*" >> "$ROLE_ARGS_FILE"
                if [ -s "$ROLE_OUTPUT_FILE" ]; then
                    cat "$ROLE_OUTPUT_FILE"
                    printf '\\n'
                fi
                exit "${UCODE_EXIT:-0}"
            fi
            printf '%s\\n' "$*" > "$UCODE_ARGS_FILE"
            cat > "$UCODE_STDIN_FILE"
            if [ -s "$UCODE_OUTPUT_FILE" ]; then
                cat "$UCODE_OUTPUT_FILE"
                printf '\\n'
            fi
            exit "${UCODE_EXIT:-0}"
        ''')
        stub('sms-pool.sh', '''
            mu300_sms_pool() { printf '%s\\n' "${TEST_SMS_POOL:-/tmp/fake-sms}"; }
        ''')
        shutil.copy2(stub_dir / 'device-usb', dash_dir / 'device-usb')

        env = os.environ.copy()
        env.update({
            'PATH': posix_path(stub_dir) + ':/usr/bin:/bin',
            'MSYS_NO_PATHCONV': '1',
            'MSYS2_ARG_CONV_EXCL': '*',
            'MU300_DASH_BIN': posix_path(dash_dir),
            'MU300_DASH_DIR': posix_path(log_dir),
            'MU300_USB_UCODE': posix_path(stub_dir / 'ucode'),
            'MU300_SMS_POOL_LIB': posix_path(stub_dir / 'sms-pool.sh'),
            'CALL_LOG': posix_path(call_log),
            'BASELINE_FILE': posix_path(baseline_file),
            'UCODE_ARGS_FILE': posix_path(ucode_args),
            'UCODE_STDIN_FILE': posix_path(ucode_stdin),
            'UCODE_OUTPUT_FILE': posix_path(ucode_output),
            'ROLE_ARGS_FILE': posix_path(role_args),
            'ROLE_OUTPUT_FILE': posix_path(role_output),
        })

        def invoke(method: str, payload: dict | None = None,
                   extra_env: dict | None = None) -> subprocess.CompletedProcess:
            run_env = env.copy()
            if extra_env:
                run_env.update(extra_env)
            return subprocess.run(
                [shell, posix_path(dash), 'call', method],
                input=json.dumps(payload or {}),
                text=True,
                capture_output=True,
                env=run_env,
                timeout=15,
                check=False,
            )

        fixture_before = snapshot(fixture)
        response = invoke('usb_get')
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(
            json.loads(response.stdout.strip()),
            {'ok': 1, 'role': 'device', 'host_supported': 0},
        )
        self.assertEqual(
            ucode_args.read_text(encoding='utf-8').strip(),
            posix_path(dash_dir / 'usb-compat.uc'),
        )
        self.assertEqual(
            json.loads(ucode_stdin.read_text(encoding='utf-8')),
            baseline_state(),
        )
        fixture_after = snapshot(fixture)
        for key in ('bin/device-usb', 'baseline.json', 'bin/sms-pool.sh'):
            self.assertEqual(fixture_after[key], fixture_before[key])

        ucode_output.unlink()
        fallback = invoke('usb_get')
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertEqual(json.loads(fallback.stdout.strip()), baseline_state())

        for kind, value in (('lan', '1'), ('lan-auto', '0')):
            response = invoke('usb_set', {'kind': kind, 'value': value})
            self.assertEqual(response.returncode, 0, response.stderr)
            self.assertEqual(
                json.loads(response.stdout.strip()),
                {'ok': 1, 'action': 'lan-auto', 'value': value},
            )

        response = invoke('usb_set', {
            'kind': 'net',
            'value': 'ecm',
            'scope': 'permanent',
            'auto': '0',
        })
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(
            json.loads(response.stdout.strip()),
            {'ok': 1, 'action': 'net'},
        )

        response = invoke('usb_set', {
            'kind': 'role',
            'value': 'device',
            'auto': '0',
        })
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(
            json.loads(response.stdout.strip()),
            {'ok': 1, 'action': 'role'},
        )

        for value in ('host', 'auto', 'device'):
            role_output.write_text(
                json.dumps({
                    'ok': 1,
                    'action': 'role',
                    'value': value,
                    'auto': '0',
                }),
                encoding='utf-8',
            )
            response = invoke(
                'usb_set',
                {'kind': 'role', 'value': value, 'auto': '0'},
            )
            self.assertEqual(response.returncode, 0, response.stderr)
            self.assertEqual(
                json.loads(response.stdout.strip()),
                {
                    'ok': 1,
                    'action': 'role',
                    'value': value,
                    'auto': '0',
                },
            )

        role_calls_before_rejections = role_args.read_text(encoding='utf-8').splitlines()
        response = invoke(
            'usb_set',
            {'kind': 'role', 'value': 'device', 'auto': '1'},
        )
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(
            json.loads(response.stdout.strip()),
            {
                'ok': 0,
                'error':
                    'Invalid boot-auto value: boot-time USB role is '
                    'disabled to preserve USB NCM SSH',
            },
        )
        self.assertEqual(
            role_args.read_text(encoding='utf-8').splitlines(),
            role_calls_before_rejections,
        )

        for value in ('host-sink', 'AUTO', ''):
            response = invoke(
                'usb_set',
                {'kind': 'role', 'value': value, 'auto': '0'},
            )
            self.assertEqual(response.returncode, 0, response.stderr)
            self.assertEqual(
                json.loads(response.stdout.strip()),
                {'ok': 0, 'error': 'Invalid USB role'},
            )
        self.assertEqual(
            role_args.read_text(encoding='utf-8').splitlines(),
            role_calls_before_rejections,
        )

        role_output.unlink()
        response = invoke(
            'usb_set',
            {'kind': 'role', 'value': 'device', 'auto': '0'},
        )
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(
            json.loads(response.stdout.strip()),
            {'ok': 0, 'error': 'USB role helper unavailable'},
        )

        calls = call_log.read_text(encoding='utf-8').splitlines()
        self.assertEqual(calls.count('set-lan-auto 1'), 1)
        self.assertEqual(calls.count('set-lan-auto 0'), 1)
        self.assertEqual(calls.count('set-net ecm permanent 0'), 1)
        self.assertEqual(
            [line for line in calls if line.startswith('set-')],
            [
                'set-lan-auto 1',
                'set-lan-auto 0',
                'set-net ecm permanent 0',
            ],
        )
        helper_path = posix_path(dash_dir / 'usb-compat.uc')
        role_calls = role_args.read_text(encoding='utf-8').splitlines()
        self.assertEqual(
            role_calls,
            [
                helper_path + ' set-role device 0',
                helper_path + ' set-role host 0',
                helper_path + ' set-role auto 0',
                helper_path + ' set-role device 0',
                helper_path + ' set-role device 0',
            ],
        )

        response = invoke('usb_set', {'kind': 'unknown', 'value': '1'})
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual(
            json.loads(response.stdout.strip()),
            {'ok': 0, 'error': 'unknown USB setting'},
        )


if __name__ == '__main__':
    unittest.main()
