#!/usr/bin/env python3
"""Offline tests for the NX302J standard UCI/netifd staging helper."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import stage


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
WORKSPACE = HERE.parents[3]
E5_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
COMMON_API_UPSTREAM = E5_ROOT / 'devices/common/infoscreen/base/api.uc'
E5_DASH_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'
LUCI_FIXTURES = HERE / 'fixtures/luci'


def git_blob(relative: str) -> bytes:
    return subprocess.check_output(
        ['git', '-C', str(E5_ROOT), 'show', 'e12e6b0:' + relative]
    ).replace(b'\r\n', b'\n')


def legacy_patched_api() -> bytes:
    canonical = git_blob('devices/common/infoscreen/base/api.uc')
    text = canonical.decode('utf8')
    patched = text.replace(stage.API_OLD, stage.API_NEW, 1).encode('utf8')
    if hashlib.sha256(patched).hexdigest() != stage.LEGACY_PATCHED_COMMON_API_SHA256:
        raise AssertionError('legacy patched api fixture hash mismatch')
    return patched


def legacy_patched_dash() -> bytes:
    canonical = git_blob('openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc')
    text = canonical.decode('utf8')
    patched = text.replace(stage.DASH_OLD, stage.DASH_NEW, 1).encode('utf8')
    if hashlib.sha256(patched).hexdigest() != stage.LEGACY_PATCHED_E5_DASH_SHA256:
        raise AssertionError('legacy patched dash fixture hash mismatch')
    return patched


def staged_upstream_api() -> bytes:
    common = runpy.run_path(
        str(E5_ROOT / 'devices/common/infoscreen/stage.py')
    )
    return common['sources']()['api.uc'].replace('\r\n', '\n').encode('utf8')


def legacy_patched_staged_api() -> bytes:
    text = staged_upstream_api().decode('utf8')
    patched = text.replace(stage.API_OLD, stage.API_NEW, 1).encode('utf8')
    if (
        hashlib.sha256(patched).hexdigest()
        != stage.LEGACY_PATCHED_STAGED_COMMON_API_SHA256
    ):
        raise AssertionError('legacy patched staged api fixture hash mismatch')
    return patched


def legacy_nx_hotspot_template() -> bytes:
    current = stage._template_bytes()
    old_header = (
        b'// Board-only extensions installed as /usr/libexec/nx302j/hotspot-uci.uc.'
    )
    replacement = (
        b'// Installed as /usr/libexec/unisoc-modem/hotspot.uc '
        b'for the UCI/netifd owner.'
    )
    if current.count(old_header) != 1:
        raise AssertionError('board module header changed')
    old = current.replace(old_header, replacement, 1)
    if hashlib.sha256(old).hexdigest() not in stage.LEGACY_NX_HOTSPOT_SHA256:
        raise AssertionError('legacy NX hotspot fixture hash mismatch')
    return old


def make_root(
    base: Path,
    *,
    profile: str = 'nx302j',
    hotspot: bytes | None = None,
    api: bytes | None = None,
    dash: bytes | None = None,
    luci: bool = False,
) -> Path:
    marker = base / stage.PROFILE_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(profile + '\n', encoding='utf8')
    for name, data in (
        (stage.HOTSPOT, hotspot),
        (stage.COMMON_API, api),
        (stage.E5_DASH, dash),
    ):
        if data is None:
            continue
        target = base / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    if luci:
        for source, target_name in (
            (LUCI_FIXTURES / 'wireless.js', stage.LUCI_WIRELESS),
            (LUCI_FIXTURES / 'luci-mod-network.menu.json', stage.LUCI_MENU),
            (LUCI_FIXTURES / 'luci-mod-network.acl.json', stage.LUCI_ACL),
        ):
            target = base / target_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
    return base


class UpstreamRecognition(unittest.TestCase):
    def test_upstream_hotspot_matches_e12e6b0_git_blob_and_only_exports_config_set(self):
        relative = 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
        upstream = git_blob(relative)
        self.assertEqual(stage._upstream_hotspot_bytes(), upstream)
        self.assertEqual(len(upstream.splitlines()), 23)
        exports = re.findall(rb'^export function ([A-Za-z0-9_]+)', upstream, re.M)
        self.assertEqual(exports, [b'config', b'set'])
        digest = hashlib.sha256(upstream).hexdigest()
        self.assertIn(digest, stage.UPSTREAM_HOTSPOT_SHA256)

    def test_current_common_api_and_dash_restore_to_upstream_blob_bytes(self):
        api = git_blob('devices/common/infoscreen/base/api.uc')
        dash = git_blob('openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc')
        self.assertEqual(
            stage.patch_common_api(COMMON_API_UPSTREAM.read_bytes()),
            api,
        )
        self.assertEqual(
            stage.patch_e5_dash(E5_DASH_UPSTREAM.read_bytes()),
            dash,
        )
        self.assertNotIn(stage.MARKER.encode(), api)
        self.assertNotIn(stage.MARKER.encode(), dash)

    def test_known_legacy_api_and_dash_patches_restore_to_upstream(self):
        api_upstream = git_blob('devices/common/infoscreen/base/api.uc')
        dash_upstream = git_blob(
            'openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'
        )
        api_restored, api_changed = stage.restore_common_api(legacy_patched_api())
        dash_restored, dash_changed = stage.restore_e5_dash(legacy_patched_dash())
        self.assertTrue(api_changed)
        self.assertTrue(dash_changed)
        self.assertEqual(api_restored, api_upstream)
        self.assertEqual(dash_restored, dash_upstream)

    def test_staged_common_api_and_its_legacy_patch_restore_without_marker(self):
        upstream = staged_upstream_api()
        self.assertIn(hashlib.sha256(upstream).hexdigest(), stage.UPSTREAM_COMMON_API_SHA256)
        restored, changed = stage.restore_common_api(legacy_patched_staged_api())
        self.assertTrue(changed)
        self.assertEqual(restored, upstream)
        self.assertNotIn(stage.MARKER.encode(), restored)
        self.assertNotIn(b'hotspot.runtime()', restored)
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                api=legacy_patched_staged_api(),
            )
            report = stage.stage(root)
            self.assertIn(stage.COMMON_API, report['changed'])
            self.assertEqual((root / stage.COMMON_API).read_bytes(), upstream)

    def test_modified_or_unknown_api_and_dash_are_rejected(self):
        api = (
            "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';\n"
            + stage.MARKER + '\nmodified\n'
        ).encode('utf8')
        with self.assertRaisesRegex(
            ValueError, 'common api.uc hotspot marker has unknown content'
        ):
            stage.restore_common_api(api)
        dash = git_blob(
            'openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'
        )
        with self.assertRaisesRegex(
            ValueError, 'e5 dash.uc hotspot marker has unknown content'
        ):
            stage.restore_e5_dash(dash + b'\n// ' + stage.MARKER.encode() + b'\n')
        with self.assertRaisesRegex(ValueError, 'unknown common api.uc source sha256'):
            stage.restore_common_api(git_blob('devices/common/infoscreen/base/api.uc') + b'\n')
        with self.assertRaisesRegex(ValueError, 'unknown e5 dash.uc source sha256'):
            stage.restore_e5_dash(dash + b'\n')

    def test_board_module_contains_nx_extensions_and_upstream_contract(self):
        source = stage._template_bytes().decode('utf8')
        self.assertIn(
            '// Board-only extensions installed as /usr/libexec/nx302j/hotspot-uci.uc.',
            source,
        )
        for name in (
            'config', 'set', 'snapshot', 'update', 'ufi_fields', 'ufi_action',
            'runtime', 'status', 'sleep_status', 'sleep_set',
        ):
            with self.subTest(name=name):
                self.assertIn('export function ' + name + '(', source)
        for contract in (
            'wireless', 'default_radio0', 'radio0', 'network.wireless',
            'wifi reload', 'unisoc.wifi-sleep', 'ufi_fields', 'ufi_action',
        ):
            with self.subTest(contract=contract):
                self.assertIn(contract, source)

    def test_old_nx_standard_uci_template_migrates_to_upstream_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                hotspot=legacy_nx_hotspot_template(),
            )
            report = stage.stage(root)
            self.assertEqual(
                set(report['changed']),
                {stage.HOTSPOT, stage.HOTSPOT_BOARD},
            )
            self.assertEqual(
                (root / stage.HOTSPOT).read_bytes(),
                git_blob(
                    'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
                ),
            )
            self.assertEqual(
                (root / stage.HOTSPOT_BOARD).read_bytes(),
                stage._template_bytes(),
            )

    def test_modified_old_nx_template_is_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            modified = bytearray(legacy_nx_hotspot_template())
            modified[-2] ^= 1
            root = make_root(Path(directory), hotspot=bytes(modified))
            with self.assertRaisesRegex(ValueError, 'hotspot.uc marker has unknown content'):
                stage.stage(root)
            self.assertFalse((root / stage.HOTSPOT_BOARD).exists())

    def test_missing_or_pinned_upstream_hotspot_gets_exact_upstream_blob(self):
        upstream = git_blob(
            'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
        )
        for initial in (None, upstream):
            with self.subTest(initial=initial is not None):
                with tempfile.TemporaryDirectory() as directory:
                    root = make_root(Path(directory), hotspot=initial)
                    report = stage.stage(root)
                    self.assertIn(stage.HOTSPOT, report['files'])
                    self.assertIn(stage.HOTSPOT_BOARD, report['files'])
                    self.assertEqual((root / stage.HOTSPOT).read_bytes(), upstream)
                    self.assertEqual(
                        (root / stage.HOTSPOT_BOARD).read_bytes(),
                        stage._template_bytes(),
                    )
                    if initial is not None:
                        self.assertNotIn(stage.HOTSPOT, report['changed'])

    def test_unknown_hotspot_source_is_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), hotspot=b'unknown upstream\n')
            before = (root / stage.PROFILE_MARKER).read_bytes()
            with self.assertRaisesRegex(ValueError, 'unknown hotspot.uc source sha256'):
                stage.stage(root)
            self.assertEqual((root / stage.PROFILE_MARKER).read_bytes(), before)

    def test_marker_with_modified_content_is_not_accepted_as_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), hotspot=(stage.MARKER + '\nmodified\n').encode('utf8'))
            with self.assertRaisesRegex(ValueError, 'marker has unknown content'):
                stage.stage(root)

    def test_nx_private_callers_import_board_module_only(self):
        board_import = (
            "import * as hotspot from '/usr/libexec/nx302j/hotspot-uci.uc';"
        )
        upstream_import = (
            "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';"
        )
        for caller in (
            WORKSPACE / 'tools/nx-display/nx-api.uc',
            HERE / 'hotspot-rpc.uc',
            HERE.parent / 'ufi-compat/nx-ufi-bridge.uc',
            HERE.parent / 'ufi-device/ufi-device.uc',
        ):
            with self.subTest(caller=caller):
                text = caller.read_text('utf8')
                self.assertIn(board_import, text)
                self.assertNotIn(upstream_import, text)
                self.assertNotIn('/opt/nx-e5/nx-hotspot.uc', text)

    def test_pinned_luci_sources_patch_without_uuid_or_secret_inputs(self):
        wireless = stage.patch_luci_wireless((LUCI_FIXTURES / 'wireless.js').read_bytes())
        menu = stage.patch_luci_menu((LUCI_FIXTURES / 'luci-mod-network.menu.json').read_bytes())
        acl = stage.patch_luci_acl((LUCI_FIXTURES / 'luci-mod-network.acl.json').read_bytes())
        self.assertEqual(hashlib.sha256(wireless).hexdigest(), stage.PATCHED_LUCI_WIRELESS_SHA256)
        self.assertEqual(hashlib.sha256(menu).hexdigest(), stage.PATCHED_LUCI_MENU_SHA256)
        self.assertEqual(hashlib.sha256(acl).hexdigest(), stage.PATCHED_LUCI_ACL_SHA256)
        text = wireless.decode('utf8')
        self.assertEqual(text.count(stage.LUCI_MARKER), 1)
        self.assertIn("object:'nxhotspot',method:'status'", text)
        self.assertIn("L.url('admin/network/nx-hotspot')", text)
        menu_data = json.loads(menu)
        self.assertNotIn('uci', menu_data['admin/network/wireless']['depends'])
        acl_data = json.loads(acl)
        role = acl_data['luci-mod-network-config']
        self.assertEqual(role['read']['ubus']['nxhotspot'], ['status'])
        self.assertEqual(role['write']['ubus']['nxhotspot'], ['set', 'update'])

    def test_luci_patch_rejects_unknown_versions_and_modified_markers(self):
        original = (LUCI_FIXTURES / 'wireless.js').read_bytes()
        with self.assertRaisesRegex(ValueError, 'unknown wireless.js'):
            stage.patch_luci_wireless(original + b'\n')
        patched = stage.patch_luci_wireless(original)
        with self.assertRaisesRegex(ValueError, 'marker has unknown content'):
            stage.patch_luci_wireless(patched + b'\n')

    def test_luci_javascript_passes_the_node_parser(self):
        node = shutil.which('node')
        if node is None:
            self.skipTest('Node.js is required for JavaScript parser tests')
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            wireless = base / 'wireless.js'
            view_file = base / 'nx-hotspot.js'
            wireless.write_bytes(stage.patch_luci_wireless((LUCI_FIXTURES / 'wireless.js').read_bytes()))
            view_file.write_bytes((HERE / 'nx-hotspot.js').read_bytes().replace(b'\r\n', b'\n'))
            for source in (wireless, view_file):
                completed = subprocess.run([node, '--check', str(source)], stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, check=False)
                self.assertEqual(completed.returncode, 0,
                                 completed.stderr.decode('utf8', errors='replace'))

    def test_hotspot_view_sends_only_changed_rpcd_fields_and_sequences_mutations(self):
        node = shutil.which('node')
        if node is None:
            self.skipTest('Node.js is required for LuCI view behavior tests')
        script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
let source = fs.readFileSync(process.argv[2], 'utf8');
source = source.replace(/\r\n/g, '\n').replace(/^'require [^']+';$/gm, '');
const calls = [];
const rpc = {
    declare(decl) {
        return function() {
            const params = {};
            (decl.params || []).forEach((name, index) => {
                if (arguments[index] !== undefined) params[name] = arguments[index];
            });
            return rpc.request(decl.object, decl.method, params);
        };
    },
    request(object, method, params) {
        calls.push({ object, method, params: JSON.parse(JSON.stringify(params)) });
        if (method === 'status')
            return Promise.resolve({ available: true, configured: true, up: true, ssid: 'old-ssid' });
        return Promise.resolve({ ok: true });
    }
};
const view = { extend(definition) { return definition; } };
const ui = { createHandlerFn(object, name) { return object[name].bind(object); }, addNotification() {} };
const sandbox = { require: undefined, rpc, view, ui, E: () => null, _: value => value,
    L: { bind(fn, context) { return fn.bind(context); } }, window: { location: { reload() {} } },
    Promise, Object, Error, console };
const hotspotView = vm.runInNewContext('(function(){\n' + source + '\n})()', sandbox);
async function apply(ssid, password, checked) {
    const instance = Object.create(hotspotView);
    instance.status = { available: true, up: true, ssid: 'old-ssid' };
    instance.enabledInput = { checked };
    instance.ssidInput = { value: ssid };
    instance.passwordInput = { value: password };
    await instance.handleApply();
    return calls.splice(0);
}
(async () => {
    const result = {};
    result.ssid = await apply('new-ssid', '', true);
    result.password = await apply('old-ssid', 'new-password', true);
    result.combined = await apply('new-ssid', 'new-password', false);
    result.noop = await apply('old-ssid', '', true);
    process.stdout.write(JSON.stringify(result));
})().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""
        with tempfile.TemporaryDirectory() as directory:
            runner = Path(directory) / 'nx-hotspot-view-test.cjs'
            runner.write_text(script, encoding='utf8')
            completed = subprocess.run([node, str(runner), str(HERE / 'nx-hotspot.js')],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr.decode('utf8', errors='replace'))
        result = json.loads(completed.stdout)
        self.assertEqual(result['ssid'][0], {'object': 'nxhotspot', 'method': 'update',
                                             'params': {'ssid': 'new-ssid'}})
        self.assertEqual(result['password'][0]['params'], {'password': 'new-password'})
        self.assertEqual([call['method'] for call in result['combined'][:2]], ['update', 'set'])
        self.assertEqual(result['combined'][0]['params'],
                         {'ssid': 'new-ssid', 'password': 'new-password'})
        self.assertEqual(result['combined'][1]['params'], {'enabled': False})
        self.assertEqual(result['noop'], [])


class RootSafety(unittest.TestCase):
    def test_host_filesystem_root_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'host filesystem root'):
            stage.stage(Path(Path.cwd().anchor))

    def test_nx302j_profile_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with self.assertRaisesRegex(ValueError, 'Missing offline NX302J profile'):
                stage.stage(base)
            root = make_root(base, profile='changxing60')
            with self.assertRaisesRegex(ValueError, 'expected nx302j'):
                stage.stage(root)

    def test_non_directory_root_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'file'
            target.write_text('x', encoding='ascii')
            with self.assertRaisesRegex(ValueError, 'target root is not a directory'):
                stage.stage(target)

    def test_output_directory_and_non_directory_parent_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            (root / stage.HOTSPOT).mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'not a file|non-file'):
                stage.stage(root)
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            blocker = root / 'usr/libexec'
            blocker.parent.mkdir(parents=True)
            blocker.write_text('not a directory', encoding='ascii')
            with self.assertRaisesRegex(ValueError, 'not a directory'):
                stage.stage(root)

    @unittest.skipIf(os.name == 'nt', 'Windows symlink creation requires extra privileges')
    def test_symlink_components_and_outputs_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            outside = root / 'outside'
            outside.mkdir()
            (root / 'usr').symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                stage.stage(root)


class StagingBehavior(unittest.TestCase):
    def test_luci_discovery_install_is_optional_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), luci=True)
            first = stage.stage(root)
            expected = {stage.HOTSPOT, stage.HOTSPOT_BOARD,
                        stage.LUCI_WIRELESS, stage.LUCI_MENU, stage.LUCI_ACL,
                        stage.HOTSPOT_RPC, stage.RPCD_HOTSPOT, stage.LUCI_VIEW,
                        stage.LUCI_MENU_APP}
            self.assertEqual(set(first['files']), expected)
            self.assertEqual(set(first['changed']), expected)
            self.assertEqual((root / stage.LUCI_WIRELESS).read_bytes(),
                             stage.patch_luci_wireless(
                                 (LUCI_FIXTURES / 'wireless.js').read_bytes()))
            self.assertEqual(stage.stage(root)['changed'], ())
            self.assertEqual(stage.check(root)['issues'], ())

    def test_minimal_root_does_not_gain_luci_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            report = stage.stage(root)
            self.assertEqual(
                report['files'],
                (stage.HOTSPOT, stage.HOTSPOT_BOARD),
            )
            self.assertFalse((root / stage.HOTSPOT_RPC).exists())
            if os.name != 'nt':
                self.assertEqual(
                    stat.S_IMODE((root / stage.HOTSPOT).stat().st_mode),
                    0o644,
                )
                self.assertEqual(
                    stat.S_IMODE((root / stage.HOTSPOT_BOARD).stat().st_mode),
                    0o644,
                )

    def test_partial_or_unknown_luci_baseline_is_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            wireless = root / stage.LUCI_WIRELESS
            wireless.parent.mkdir(parents=True, exist_ok=True)
            wireless.write_bytes((LUCI_FIXTURES / 'wireless.js').read_bytes())
            with self.assertRaisesRegex(ValueError, 'supplied together'):
                stage.stage(root)
            self.assertFalse((root / stage.HOTSPOT).exists())
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), luci=True)
            wireless = root / stage.LUCI_WIRELESS
            wireless.write_bytes(wireless.read_bytes() + b'\n')
            with self.assertRaisesRegex(ValueError, 'unknown wireless.js'):
                stage.stage(root)
            self.assertFalse((root / stage.HOTSPOT).exists())

    def test_upstream_api_and_dash_are_validated_without_rewriting(self):
        with tempfile.TemporaryDirectory() as directory:
            api = git_blob('devices/common/infoscreen/base/api.uc')
            dash = git_blob('openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc')
            root = make_root(Path(directory), api=api, dash=dash)
            unrelated = root / 'etc/unrelated.conf'
            unrelated.write_bytes(b'preserve-me\x00\n')
            unrelated_stat = unrelated.stat()
            first = stage.stage(root)
            self.assertEqual(
                set(first['changed']),
                {stage.HOTSPOT, stage.HOTSPOT_BOARD},
            )
            self.assertNotIn(stage.COMMON_API, first['files'])
            self.assertNotIn(stage.E5_DASH, first['files'])
            self.assertEqual((root / stage.COMMON_API).read_bytes(), api)
            self.assertEqual((root / stage.E5_DASH).read_bytes(), dash)
            self.assertEqual(unrelated.read_bytes(), b'preserve-me\x00\n')
            self.assertEqual(unrelated.stat().st_mtime_ns, unrelated_stat.st_mtime_ns)
            self.assertEqual(stage.stage(root)['changed'], ())
            self.assertEqual(stage.check(root)['issues'], ())

    def test_legacy_api_and_dash_patches_migrate_to_upstream_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                api=legacy_patched_api(),
                dash=legacy_patched_dash(),
            )
            first = stage.stage(root)
            self.assertEqual(
                set(first['changed']),
                {stage.HOTSPOT, stage.HOTSPOT_BOARD,
                 stage.COMMON_API, stage.E5_DASH},
            )
            self.assertEqual(
                (root / stage.COMMON_API).read_bytes(),
                git_blob('devices/common/infoscreen/base/api.uc'),
            )
            self.assertEqual(
                (root / stage.E5_DASH).read_bytes(),
                git_blob('openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'),
            )
            self.assertEqual(stage.stage(root)['changed'], ())
            self.assertEqual(stage.check(root)['issues'], ())

    def test_check_never_writes_or_creates_managed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = sorted((path.relative_to(root).as_posix(), path.stat().st_mtime_ns)
                            for path in root.rglob('*'))
            report = stage.check(root)
            after = sorted((path.relative_to(root).as_posix(), path.stat().st_mtime_ns)
                           for path in root.rglob('*'))
            self.assertIn('missing:' + stage.HOTSPOT, report['issues'])
            self.assertEqual(before, after)

    def test_cli_check_reports_missing_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = stage.main(['--root', str(root), '--check'])
            self.assertEqual(code, 2)
            self.assertIn('missing:' + stage.HOTSPOT, stderr.getvalue())
            self.assertFalse((root / stage.HOTSPOT).exists())

    def test_unrecognized_optional_anchor_is_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                api=(b"import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';\n"
                     b'function wifi_status() { return null; }\n'),
            )
            with self.assertRaisesRegex(ValueError, 'unknown common api.uc source sha256'):
                stage.stage(root)
            self.assertFalse((root / stage.HOTSPOT).exists())

    def test_failed_multi_file_stage_rolls_back_without_partial_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            api = git_blob('devices/common/infoscreen/base/api.uc')
            dash = git_blob('openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc')
            root = make_root(Path(directory), api=api, dash=dash)
            original_api = (root / stage.COMMON_API).read_bytes()
            original_dash = (root / stage.E5_DASH).read_bytes()
            real_replace = os.replace
            calls = {'count': 0}

            def flaky_replace(src, dst):
                calls['count'] += 1
                if calls['count'] == 2:
                    raise OSError('simulated replace failure')
                return real_replace(src, dst)

            with mock.patch.object(
                stage, '_replace_file', side_effect=flaky_replace
            ) if os.name == 'nt' else mock.patch.object(
                stage.os, 'replace', side_effect=flaky_replace
            ):
                with self.assertRaises(OSError):
                    stage.stage(root)
            self.assertFalse((root / stage.HOTSPOT).exists())
            self.assertFalse((root / stage.HOTSPOT_BOARD).exists())
            self.assertEqual((root / stage.COMMON_API).read_bytes(), original_api)
            self.assertEqual((root / stage.E5_DASH).read_bytes(), original_dash)
            self.assertEqual(list(root.rglob('*.hotspot-compat.tmp')), [])
            self.assertEqual(list(root.rglob('*.hotspot-restore.tmp')), [])
            report = stage.stage(root)
            self.assertEqual(
                set(report['changed']),
                {stage.HOTSPOT, stage.HOTSPOT_BOARD},
            )
            self.assertEqual(stage.check(root)['issues'], ())

    def test_unique_temps_and_fsync_precede_atomic_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            api = git_blob('devices/common/infoscreen/base/api.uc')
            dash = git_blob('openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc')
            root = make_root(Path(directory), api=api, dash=dash)
            fixed = root / 'usr/libexec/unisoc-modem/.hotspot.uc.hotspot-compat.tmp'
            fixed.parent.mkdir(parents=True, exist_ok=True)
            fixed.write_bytes(b'preexisting-compatible-name\n')
            real_fsync = os.fsync
            real_replace = os.replace
            events = []

            def record_fsync(descriptor):
                events.append(('fsync', descriptor))
                return real_fsync(descriptor)

            def record_replace(source, destination):
                events.append(('replace', Path(destination)))
                return real_replace(source, destination)

            with mock.patch.object(stage.os, 'fsync', side_effect=record_fsync) as synced, \
                    mock.patch.object(stage.os, 'replace', side_effect=record_replace):
                report = stage.stage(root)
            self.assertEqual(len(report['changed']), 2)
            first_replace = next(index for index, event in enumerate(events)
                                 if event[0] == 'replace')
            self.assertEqual(len([event for event in events[:first_replace]
                                  if event[0] == 'fsync']), 2)
            self.assertGreaterEqual(synced.call_count, 2)
            self.assertEqual(fixed.read_bytes(), b'preexisting-compatible-name\n')
            self.assertEqual(stage.check(root)['issues'], ())

    def test_stage_source_has_no_device_or_service_execution_path(self):
        source = (HERE / 'stage.py').read_text('utf8')
        for forbidden in ('import subprocess', 'os.system(', 'os.popen(', 'adb ', 'ssh '):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == '__main__':
    unittest.main()
