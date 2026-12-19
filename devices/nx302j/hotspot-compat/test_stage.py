#!/usr/bin/env python3
"""Offline safety and idempotence tests for the NX302J staging helper."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import stage


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
WORKSPACE = HERE.parents[3]
E5_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
MU300_UPSTREAM = (
    WORKSPACE
    / 'mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/hotspot.uc'
)
U30PRO_UPSTREAM = (
    WORKSPACE
    / 'reference/mu300-u30pro/openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/hotspot.uc'
)
COMMON_API_UPSTREAM = E5_ROOT / 'devices/common/infoscreen/base/api.uc'
E5_DASH_UPSTREAM = E5_ROOT / 'openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc'
LUCI_FIXTURES = HERE / 'fixtures/luci'


def api_fixture() -> bytes:
    return (
        "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';\n"
        "\n"
        + stage.API_OLD
        + "\treturn st;\n"
        "}\n"
    ).encode('utf8')


def dash_fixture() -> bytes:
    return (
        "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';\n"
        "\n"
        + stage.DASH_OLD
        + "    return { radio: ap.radio, live: live };\n"
        "}\n"
    ).encode('utf8')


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
    def test_current_common_api_and_dashboard_sources_match_patch_anchors(self):
        api = stage.patch_common_api(COMMON_API_UPSTREAM.read_bytes())
        dash = stage.patch_e5_dash(E5_DASH_UPSTREAM.read_bytes())
        self.assertEqual(api.decode('utf8').count(stage.MARKER), 1)
        self.assertEqual(dash.decode('utf8').count(stage.MARKER), 1)
        self.assertIn('hotspot.runtime()', api.decode('utf8'))
        self.assertIn('hotspot.runtime()', dash.decode('utf8'))

    def test_patched_status_uses_only_the_standalone_hostapd_owner(self):
        api = stage.patch_common_api(COMMON_API_UPSTREAM.read_bytes()).decode('utf8')
        dash = stage.patch_e5_dash(E5_DASH_UPSTREAM.read_bytes()).decode('utf8')
        self.assertIn("let st = hotspot.runtime()?.[cfg.radio];", api)
        self.assertNotIn("ubus_call('network.wireless', 'status')?.[cfg.radio]", api)
        self.assertIn("radio=hotspot.runtime()?.[ap.radio]", dash)
        self.assertNotIn("radio=runtime?.[ap.radio] ?? hotspot.runtime()", dash)

    def test_marker_with_modified_optional_content_is_rejected(self):
        api = (
            "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';\n"
            + stage.MARKER + '\nmodified\n'
        ).encode('utf8')
        dash = (
            "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';\n"
            + stage.MARKER + '\nmodified\n'
        ).encode('utf8')
        with self.assertRaisesRegex(ValueError, 'common api.uc hotspot marker has unknown content'):
            stage.patch_common_api(api)
        with self.assertRaisesRegex(ValueError, 'e5 dash.uc hotspot marker has unknown content'):
            stage.patch_e5_dash(dash)

    def test_pinned_e5_mu300_and_live_u30pro_sources_are_accepted_and_patched(self):
        expected = {
            E5_UPSTREAM: stage.UPSTREAM_HOTSPOT_SHA256,
            MU300_UPSTREAM: stage.UPSTREAM_HOTSPOT_SHA256,
            U30PRO_UPSTREAM: stage.UPSTREAM_HOTSPOT_SHA256,
        }
        for source in expected:
            with self.subTest(source=source.name):
                raw = source.read_bytes()
                normalized = hashlib.sha256(raw.replace(b'\r\n', b'\n')).hexdigest()
                self.assertIn(normalized, stage.UPSTREAM_HOTSPOT_SHA256)
                with tempfile.TemporaryDirectory() as directory:
                    root = make_root(Path(directory), hotspot=source.read_bytes())
                    report = stage.stage(root)
                    self.assertIn(stage.HOTSPOT, report['changed'])
                    self.assertEqual(
                        (root / stage.HOTSPOT).read_bytes(),
                        stage._template_bytes(),
                    )

    def test_live_u30pro_hotspot_base_patches_the_common_infoscreen_api(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                hotspot=U30PRO_UPSTREAM.read_bytes(),
                api=COMMON_API_UPSTREAM.read_bytes(),
            )
            report = stage.stage(root)
            self.assertEqual(
                set(report['changed']),
                {stage.HOTSPOT, stage.COMMON_API},
            )
            patched_api = (root / stage.COMMON_API).read_text(encoding='utf8')
            self.assertIn('hotspot.runtime()', patched_api)
            self.assertNotIn("ubus_call('network.wireless', 'status')?.[cfg.radio]", patched_api)

    def test_unknown_hotspot_source_is_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), hotspot=b'unknown upstream\n')
            marker = root / stage.PROFILE_MARKER
            before = marker.read_bytes()
            with self.assertRaisesRegex(ValueError, 'unknown hotspot.uc source sha256'):
                stage.stage(root)
            self.assertEqual(marker.read_bytes(), before)
            self.assertFalse((root / stage.HOTSPOT).read_bytes().startswith(b'// NX302J'))

    def test_marker_with_modified_content_is_not_accepted_as_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                hotspot=(stage.MARKER + '\nmodified\n').encode('utf8'),
            )
            with self.assertRaisesRegex(ValueError, 'marker has unknown content'):
                stage.stage(root)

    def test_pinned_luci_sources_patch_without_uuid_or_secret_inputs(self):
        wireless = stage.patch_luci_wireless(
            (LUCI_FIXTURES / 'wireless.js').read_bytes())
        menu = stage.patch_luci_menu(
            (LUCI_FIXTURES / 'luci-mod-network.menu.json').read_bytes())
        acl = stage.patch_luci_acl(
            (LUCI_FIXTURES / 'luci-mod-network.acl.json').read_bytes())

        self.assertEqual(
            hashlib.sha256(wireless).hexdigest(),
            stage.PATCHED_LUCI_WIRELESS_SHA256,
        )
        self.assertEqual(
            hashlib.sha256(menu).hexdigest(),
            stage.PATCHED_LUCI_MENU_SHA256,
        )
        self.assertEqual(
            hashlib.sha256(acl).hexdigest(),
            stage.PATCHED_LUCI_ACL_SHA256,
        )
        text = wireless.decode('utf8')
        self.assertEqual(text.count(stage.LUCI_MARKER), 1)
        self.assertIn("object:'nxhotspot',method:'status'", text)
        self.assertIn("L.url('admin/network/nx-hotspot')", text)
        self.assertIn('getAssocList:()=>Promise.resolve([])', text)
        self.assertIn(
            "if(inst.isNxHotspot){btns=[E('button'",
            text,
        )

        menu_data = json.loads(menu)
        self.assertNotIn(
            'uci', menu_data['admin/network/wireless']['depends'])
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
            wireless.write_bytes(stage.patch_luci_wireless(
                (LUCI_FIXTURES / 'wireless.js').read_bytes()))
            view_file.write_bytes(
                (HERE / 'nx-hotspot.js').read_bytes().replace(b'\r\n', b'\n'))
            for source in (wireless, view_file):
                completed = subprocess.run(
                    [node, '--check', str(source)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                self.assertEqual(
                    completed.returncode,
                    0,
                    completed.stderr.decode('utf8', errors='replace'),
                )

    def test_hotspot_view_sends_only_changed_rpcd_fields_and_sequences_mutations(self):
        node = shutil.which('node')
        if node is None:
            self.skipTest('Node.js is required for LuCI view behavior tests')
        script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
let source = fs.readFileSync(process.argv[2], 'utf8');
source = source.replace(/\r\n/g, '\n');
source = source.replace(/^'require [^']+';$/gm, '');
const calls = [];
const rpc = {
    declare(decl) {
        return function() {
            const params = {};
            (decl.params || []).forEach((name, index) => {
                if (arguments[index] !== undefined)
                    params[name] = arguments[index];
            });
            return rpc.request(decl.object, decl.method, params);
        };
    },
    request(object, method, params) {
        calls.push({ object, method, params: JSON.parse(JSON.stringify(params)) });
        if (method === 'status')
            return Promise.resolve({ available: true, configured: true, up: true,
                ssid: 'old-ssid' });
        return Promise.resolve({ ok: true });
    }
};
const view = { extend(definition) { return definition; } };
const ui = {
    createHandlerFn(object, name) { return object[name].bind(object); },
    addNotification() {}
};
const sandbox = {
    require: undefined,
    rpc,
    view,
    ui,
    E: () => null,
    _: value => value,
    L: { bind(fn, context) { return fn.bind(context); } },
    window: { location: { reload() {} } },
    Promise,
    Object,
    Error,
    console
};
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
})().catch(error => {
    console.error(error && error.stack || error);
    process.exit(1);
});
"""
        with tempfile.TemporaryDirectory() as directory:
            runner = Path(directory) / 'nx-hotspot-view-test.cjs'
            runner.write_text(script, encoding='utf8')
            completed = subprocess.run(
                [node, str(runner), str(HERE / 'nx-hotspot.js')],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stderr.decode('utf8', errors='replace'),
        )
        result = json.loads(completed.stdout)
        self.assertEqual(result['ssid'][0], {
            'object': 'nxhotspot',
            'method': 'update',
            'params': {'ssid': 'new-ssid'},
        })
        self.assertEqual(result['password'][0]['params'], {
            'password': 'new-password',
        })
        self.assertEqual(
            [call['method'] for call in result['combined'][:2]],
            ['update', 'set'],
        )
        self.assertEqual(result['combined'][0]['params'], {
            'ssid': 'new-ssid',
            'password': 'new-password',
        })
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
            output = root / stage.HOTSPOT
            output.mkdir(parents=True)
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

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            target = root / 'target'
            target.write_text('target', encoding='ascii')
            output = root / stage.HOTSPOT
            output.parent.mkdir(parents=True)
            output.symlink_to(target)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                stage.stage(root)


class StagingBehavior(unittest.TestCase):
    def test_luci_discovery_install_is_optional_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), luci=True)
            first = stage.stage(root)
            expected = {
                stage.HOTSPOT,
                stage.LUCI_WIRELESS,
                stage.LUCI_MENU,
                stage.LUCI_ACL,
                stage.HOTSPOT_RPC,
                stage.RPCD_HOTSPOT,
                stage.LUCI_VIEW,
                stage.LUCI_MENU_APP,
            }
            self.assertEqual(set(first['files']), expected)
            self.assertEqual(set(first['changed']), expected)
            self.assertEqual(
                (root / stage.LUCI_WIRELESS).read_bytes(),
                stage.patch_luci_wireless(
                    (LUCI_FIXTURES / 'wireless.js').read_bytes()),
            )
            self.assertIn(
                'Manage hotspot',
                (root / stage.LUCI_WIRELESS).read_text('utf8'),
            )
            self.assertEqual(
                (root / stage.LUCI_MENU_APP).read_bytes(),
                stage._optional_template(
                    'luci-app-nx-hotspot.json', 'admin/network/nx-hotspot'),
            )
            self.assertEqual(stage.stage(root)['changed'], ())
            self.assertEqual(stage.check(root)['issues'], ())

    def test_minimal_root_does_not_gain_luci_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            report = stage.stage(root)
            self.assertEqual(report['files'], (stage.HOTSPOT,))
            self.assertFalse((root / stage.HOTSPOT_RPC).exists())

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

    def test_optional_common_fallbacks_are_patched_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                api=api_fixture(),
                dash=dash_fixture(),
            )
            unrelated = root / 'etc/unrelated.conf'
            unrelated.write_bytes(b'preserve-me\x00\n')
            unrelated_stat = unrelated.stat()

            first = stage.stage(root)
            self.assertEqual(set(first['changed']), {
                stage.HOTSPOT,
                stage.COMMON_API,
                stage.E5_DASH,
            })
            self.assertIn('hotspot.runtime()', (root / stage.COMMON_API).read_text('utf8'))
            self.assertIn('hotspot.runtime()', (root / stage.E5_DASH).read_text('utf8'))
            self.assertEqual(unrelated.read_bytes(), b'preserve-me\x00\n')
            self.assertEqual(unrelated.stat().st_mtime_ns, unrelated_stat.st_mtime_ns)

            second = stage.stage(root)
            self.assertEqual(second['changed'], ())
            checked = stage.check(root)
            self.assertEqual(checked['issues'], ())
            self.assertEqual(unrelated.read_bytes(), b'preserve-me\x00\n')
            self.assertEqual(unrelated.stat().st_mtime_ns, unrelated_stat.st_mtime_ns)

    def test_check_never_writes_or_creates_managed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = sorted(
                (path.relative_to(root).as_posix(), path.stat().st_mtime_ns)
                for path in root.rglob('*')
            )
            report = stage.check(root)
            after = sorted(
                (path.relative_to(root).as_posix(), path.stat().st_mtime_ns)
                for path in root.rglob('*')
            )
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
                api=(
                    b"import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';\n"
                    b'function wifi_status() { return null; }\n'
                ),
            )
            with self.assertRaisesRegex(ValueError, 'unrecognized common api.uc'):
                stage.stage(root)
            self.assertFalse((root / stage.HOTSPOT).exists())

    def test_failed_multi_file_stage_rolls_back_without_partial_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                api=api_fixture(),
                dash=dash_fixture(),
            )
            original_api = (root / stage.COMMON_API).read_bytes()
            original_dash = (root / stage.E5_DASH).read_bytes()
            real_replace = os.replace
            calls = {'count': 0}

            def flaky_replace(src, dst):
                calls['count'] += 1
                if calls['count'] == 2:
                    raise OSError('simulated replace failure')
                return real_replace(src, dst)

            with mock.patch.object(stage.os, 'replace', side_effect=flaky_replace):
                with self.assertRaises(OSError):
                    stage.stage(root)
            self.assertFalse((root / stage.HOTSPOT).exists())
            self.assertEqual((root / stage.COMMON_API).read_bytes(), original_api)
            self.assertEqual((root / stage.E5_DASH).read_bytes(), original_dash)
            self.assertEqual(list(root.rglob('*.hotspot-compat.tmp')), [])
            self.assertEqual(list(root.rglob('*.hotspot-restore.tmp')), [])

            report = stage.stage(root)
            self.assertEqual(set(report['changed']), {
                stage.HOTSPOT,
                stage.COMMON_API,
                stage.E5_DASH,
            })
            self.assertEqual(stage.check(root)['issues'], ())

    def test_unique_temps_and_fsync_precede_atomic_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                api=api_fixture(),
                dash=dash_fixture(),
            )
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

            self.assertEqual(len(report['changed']), 3)
            first_replace = next(
                index for index, event in enumerate(events)
                if event[0] == 'replace'
            )
            self.assertEqual(
                len([event for event in events[:first_replace] if event[0] == 'fsync']),
                3,
            )
            self.assertGreaterEqual(synced.call_count, 3)
            self.assertEqual(fixed.read_bytes(), b'preexisting-compatible-name\n')
            self.assertEqual(stage.check(root)['issues'], ())

    def test_stage_source_has_no_device_or_service_execution_path(self):
        source = (HERE / 'stage.py').read_text('utf8')
        for forbidden in (
            'import subprocess',
            'os.system(',
            'os.popen(',
            'adb ',
            'ssh ',
            'ubus ',
            'uci commit',
            'wifi reload',
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == '__main__':
    unittest.main()
