from __future__ import annotations

import gzip
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
HELPER = HERE / 'screen-usb-network'
WRAPPER = HERE / 'device-usb-wrapper.sh'
GENERATOR = HERE / 'generate.py'
LIVE_DEVICE_USB = (
    REPO / 'mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/device-usb'
)
ROLE_WRAPPER = REPO / 'e5-linux/devices/nx302j/screen-usb-role/device-usb-wrapper.sh'
BASE_SETTINGS = REPO / 'e5-linux/devices/common/infoscreen/base/settings.uc'
CONTRACTS_PATH = (
    REPO / 'e5-linux/devices/nx302j/screen-settings-contract/contracts.py'
)
CONSUMER_INIT = r'''#!/bin/sh
read_usb_boot_policy() {
    for p in /disk/openwrt/etc/unisoc-modem/usb-boot.conf \
             /disk/etc/unisoc-modem/usb-boot.conf; do
        mode=$(sed -n 's/^mode=//p' "$p" | head -n1)
        case $mode in
            ecm) MU300_USBNET='ecm ncm' ;;
            ncm) MU300_USBNET='ncm ecm' ;;
            rndis) MU300_USBNET='rndis ncm' ;;
        esac
    done
}
[ "$root_mounted" = 1 ] && read_usb_boot_policy
''' + '\n'


def cpio_record(name, data, mode=0o100755, ino=1):
    encoded = name.encode('utf-8') + b'\x00'
    fields = (
        ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(encoded), 0
    )
    header = b'070701' + b''.join(f'{value:08x}'.encode('ascii') for value in fields)
    record = bytearray(header + encoded)
    record.extend(b'\x00' * ((-len(record)) % 4))
    record.extend(data)
    record.extend(b'\x00' * ((-len(record)) % 4))
    return bytes(record)


def cpio_archive(files):
    result = bytearray()
    for index, (name, data) in enumerate(files.items(), 1):
        result.extend(cpio_record(name, data, ino=index))
    result.extend(cpio_record('TRAILER!!!', b'', mode=0, ino=0))
    return bytes(result)


def lz4_literal_frame(data):
    length = len(data)
    token = min(length, 15) << 4
    block = bytearray([token])
    if length >= 15:
        remainder = length - 15
        while remainder >= 255:
            block.append(255)
            remainder -= 255
        block.append(remainder)
    block.extend(data)
    return (
        (0x184C2102).to_bytes(4, 'little')
        + len(block).to_bytes(4, 'little')
        + bytes(block)
    )


def boot_image(archives):
    ramdisk = b''.join(lz4_literal_frame(archive) for archive in archives)
    kernel = b'KERNEL!!'
    header = bytearray(4096)
    header[:8] = b'ANDROID!'
    header[8:12] = len(kernel).to_bytes(4, 'little')
    header[12:16] = len(ramdisk).to_bytes(4, 'little')
    header[40:44] = (4).to_bytes(4, 'little')
    kernel_page = kernel + b'\x00' * (4096 - len(kernel))
    return bytes(header) + kernel_page + ramdisk

FAKE_BASE = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

path = Path(os.environ["FAKE_STATE"])
state = json.loads(path.read_text(encoding="utf-8"))
usb = state["usb"]
args = sys.argv[1:]
op = args[0] if args else "get"

def save():
    path.write_text(json.dumps(state), encoding="utf-8")

if op == "get":
    print(json.dumps(usb))
    raise SystemExit(0)

state.setdefault("calls", []).append(args)
if op == "net-list":
    print(json.dumps({"ok": True, "delegated": args}))
    save()
    raise SystemExit(0)

if op == "set-net":
    mode, scope, auto_s = args[1:4]
    auto = int(auto_s)
    count = state.get("net_writes", 0) + 1
    state["net_writes"] = count
    failure = state.get("fail", "")
    if count > 1 and failure in (
        "net-partial", "net-readback-mismatch", "net-boot-mismatch"
    ):
        usb.update(net_mode=mode, net_scope=scope, net_auto=auto,
                   net_policy_error=0,
                   net_next=mode if auto else "ncm",
                   net_boot={"mode": mode if auto else "", "error": ""})
        save()
        print(json.dumps({"ok": True}))
        raise SystemExit(0)
    if failure == "net-without-enriched-boot":
        usb.update(net_mode=mode, net_scope=scope, net_auto=auto,
                   net_policy_error=0,
                   net_next=mode if auto else "ncm")
        usb.pop("net_boot", None)
        save()
        print(json.dumps({"ok": True}))
        raise SystemExit(0)
    if count > 1 and failure == "net-rollback-fail":
        save()
        print(json.dumps({"ok": False, "error": "rollback denied"}))
        raise SystemExit(1)
    if failure == "net-reject":
        save()
        print(json.dumps({"ok": False, "error": "Cannot save USB network policy"}))
        raise SystemExit(1)
    if failure == "net-partial":
        usb.update(net_mode=mode, net_scope=scope, net_policy_error=1)
        save()
        print(json.dumps({"ok": False, "error": "Cannot save USB network policy"}))
        raise SystemExit(1)
    if failure == "net-rollback-fail":
        usb.update(net_mode=mode, net_scope=scope, net_policy_error=1)
        save()
        print(json.dumps({"ok": False, "error": "Cannot save USB network policy"}))
        raise SystemExit(1)
    if failure == "net-readback-mismatch":
        old_auto = usb["net_auto"]
        usb.update(net_mode=mode, net_scope=scope, net_auto=old_auto,
                   net_policy_error=0,
                   net_boot={"mode": "", "error": ""})
        save()
        print(json.dumps({"ok": True}))
        raise SystemExit(0)
    if failure == "net-boot-mismatch":
        usb.update(net_mode=mode, net_scope=scope, net_auto=auto,
                   net_policy_error=1, net_next="ncm",
                   net_boot={"mode": "ncm", "error": ""})
        save()
        print(json.dumps({"ok": True}))
        raise SystemExit(0)
    usb.update(net_mode=mode, net_scope=scope, net_auto=auto,
               net_policy_error=0, net_next=mode if auto else "ncm",
               net_boot={"mode": mode if auto else "", "error": ""})
    save()
    print(json.dumps({"ok": True}))
    raise SystemExit(0)

if op == "set-lan-auto":
    value = int(args[1])
    count = state.get("lan_writes", 0) + 1
    state["lan_writes"] = count
    failure = state.get("fail", "")
    if count > 1 and failure in ("lan-partial", "lan-rollback-fail"):
        if failure == "lan-rollback-fail":
            save()
            print(json.dumps({"ok": False, "error": "rollback denied"}))
            raise SystemExit(1)
        usb["lan_auto"] = value
        usb["net_mode"] = state.get("lan_old_mode", "ncm")
        save()
        print(json.dumps({"ok": True}))
        raise SystemExit(0)
    if failure == "lan-reject":
        save()
        print(json.dumps({"ok": False, "error": "USB host mode is required"}))
        raise SystemExit(1)
    if failure in ("lan-partial", "lan-rollback-fail"):
        state["lan_old_mode"] = usb["net_mode"]
        usb["lan_auto"] = value
        usb["net_mode"] = "ecm" if usb["net_mode"] != "ecm" else "ncm"
        save()
        print(json.dumps({"ok": False, "error": "LAN policy failed partially"}))
        raise SystemExit(1)
    if failure == "lan-readback-mismatch":
        save()
        print(json.dumps({"ok": True}))
        raise SystemExit(0)
    if (
        (state.get("lan_add_member") and value == 1)
        or (state.get("lan_add_member_on_disable") and value == 0)
    ):
        member = Path(os.environ["NX302J_SCREEN_USB_NETWORK_NET_CLASS"]) / "hostusb0"
        member.mkdir(exist_ok=True)
        (member / "master").write_text("../../br-lan", encoding="utf-8")
    usb["lan_auto"] = value
    save()
    print(json.dumps({"ok": True}))
    raise SystemExit(0)

save()
print(json.dumps({"ok": False, "error": "unexpected fake command"}))
raise SystemExit(2)
'''


def load_contracts():
    spec = importlib.util.spec_from_file_location('nx_contracts', CONTRACTS_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def shell_path():
    candidates = [
        shutil.which('sh'),
        r'C:\Program Files\Git\usr\bin\sh.exe',
        r'C:\Program Files\Git\bin\sh.exe',
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


class Fixture:
    def __init__(self, base: Path):
        self.root = Path(tempfile.mkdtemp(prefix='case-', dir=str(base)))
        self.fake = self.root / 'fake_device_usb.py'
        self.fake.write_text(FAKE_BASE, encoding='utf-8')
        self.state_path = self.root / 'state.json'
        self.kconfig = self.root / 'config.gz'
        self.net_class = self.root / 'net'
        self.net_class.mkdir()
        for name in ('usb0', 'wlan0', 'eth9'):
            entry = self.net_class / name
            entry.mkdir()
            target = '../../br-lan' if name != 'eth9' else '../../wan'
            (entry / 'master').write_text(target, encoding='utf-8')
        self.lock = self.root / 'lock' / 'network.lock'
        self.boot_image = self.root / 'boot.img'
        self.set_boot_init(CONSUMER_INIT)
        self.set_usb()
        self.set_kernel_config(['ncm', 'ecm', 'rndis'])

    def set_boot_init(self, init_text, override=None):
        archives = [cpio_archive({'init': init_text.encode('utf-8')})]
        if override is not None:
            archives.append(cpio_archive({'init': override.encode('utf-8')}))
        self.boot_image.write_bytes(boot_image(archives))

    def set_boot_bytes(self, data):
        self.boot_image.write_bytes(data)

    def set_kernel_config(self, modes):
        lines = ['CONFIG_USB_CONFIGFS=y', 'CONFIG_USB_F_ECM=y']
        table = {
            'ncm': 'CONFIG_USB_CONFIGFS_NCM=y',
            'ecm': 'CONFIG_USB_CONFIGFS_ECM=y',
            'rndis': 'CONFIG_USB_CONFIGFS_RNDIS=y',
        }
        lines.extend(table[mode] for mode in modes)
        with gzip.open(self.kconfig, 'wt', encoding='utf-8') as stream:
            stream.write('\n'.join(lines) + '\n')

    def set_usb(self, **overrides):
        usb = {
            'ok': 1,
            'role': 'device',
            'role_auto': 0,
            'net_mode': 'ncm',
            'net_scope': 'permanent',
            'net_auto': 0,
            'net_available': 1,
            'net_current': 'ncm',
            'net_next': 'ncm',
            'net_policy_error': 0,
            'net_boot': {'mode': '', 'error': ''},
            'lan_auto': 0,
        }
        usb.update(overrides)
        state = {
            'usb': usb,
            'calls': [],
            'fail': '',
            'net_writes': 0,
            'lan_writes': 0,
        }
        self.state_path.write_text(json.dumps(state), encoding='utf-8')

    def update_state(self, **values):
        state = json.loads(self.state_path.read_text(encoding='utf-8'))
        state.update(values)
        self.state_path.write_text(json.dumps(state), encoding='utf-8')

    def state(self):
        return json.loads(self.state_path.read_text(encoding='utf-8'))

    def env(self):
        env = os.environ.copy()
        env.update(
            {
                'PYTHONDONTWRITEBYTECODE': '1',
                'FAKE_STATE': str(self.state_path),
                'NX302J_SCREEN_USB_NETWORK_BASE': str(self.fake),
                'NX302J_SCREEN_USB_NETWORK_KCONFIG': str(self.kconfig),
                'NX302J_SCREEN_USB_NETWORK_LOCK': str(self.lock),
                'NX302J_SCREEN_USB_NETWORK_NET_CLASS': str(self.net_class),
                'NX302J_SCREEN_USB_NETWORK_BRIDGE': 'br-lan',
                'NX302J_SCREEN_USB_NETWORK_BOOT_IMAGE': str(self.boot_image),
            }
        )
        return env

    def run(self, *args, stdin=None, env=None):
        result = subprocess.run(
            [sys.executable, str(HELPER), *args],
            input=stdin,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env or self.env(),
            check=False,
        )
        try:
            payload = json.loads(result.stdout)
        except ValueError as error:
            raise AssertionError(
                f'invalid JSON for {args}: {result.stdout!r} / {result.stderr!r}'
            ) from error
        return result, payload

    def get(self):
        result = subprocess.run(
            [sys.executable, str(self.fake), 'get'],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.env(),
            check=True,
        )
        return result.stdout

    def helper_get(self):
        _result, payload = self.run('get', stdin=self.get())
        return payload


class ScreenUsbNetworkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = HERE / '.tmp-tests'
        cls.tmp.mkdir(exist_ok=True)
        cls.contracts = load_contracts()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.fx = Fixture(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.fx.root, ignore_errors=True)

    def test_lz4_block_decoder_handles_overlapping_backreferences(self):
        functions = runpy.run_path(str(HELPER), run_name='nx_screen_usb_network_test')
        decode = functions['_lz4_block']
        block = bytes([0x32]) + b'ABC' + (3).to_bytes(2, 'little')
        self.assertEqual(decode(block), b'ABCABCABC')

    def test_block_device_read_uses_busybox_compatible_dd_options(self):
        functions = runpy.run_path(str(HELPER), run_name='nx_screen_usb_network_dd_test')
        fake_result = type(
            'Result', (), {'returncode': 0, 'stdout': b'\x00' * 4096}
        )()
        path = self.fx.boot_image
        with (
            mock.patch.object(functions['stat'], 'S_ISREG', return_value=False),
            mock.patch.object(functions['stat'], 'S_ISBLK', return_value=True),
            mock.patch.object(
                functions['subprocess'], 'run', return_value=fake_result
            ) as run,
        ):
            data = functions['_read_boot_bytes'](path, 8192, 4096)
        self.assertEqual(data, b'\x00' * 4096)
        command = run.call_args.args[0]
        self.assertEqual(
            command,
            ['dd', 'bs=4096', 'if=' + str(path), 'skip=2', 'count=1'],
        )
        self.assertNotIn('status=none', command)

    def test_get_reports_kernel_modes_and_honest_lan_readonly(self):
        state = self.fx.helper_get()
        self.assertIs(state['ok'], True)
        self.assertEqual(state['net_supported'], ['ncm', 'ecm', 'rndis'])
        fields = state['usb_network_contract']['fields']
        for name in ('usb_net_mode', 'usb_net_scope', 'usb_net_auto'):
            self.assertEqual(fields[name]['access'], 'writable')
            self.assertIs(fields[name]['readonly'], False)
        self.assertEqual(fields['usb_lan_auto']['access'], 'readonly')
        self.assertIs(fields['usb_lan_auto']['readonly'], True)
        self.assertIn('lan_auto_requires_host_role', fields['usb_lan_auto']['diagnostic'])
        self.assertIs(state['net_auto'], False)
        self.assertIs(state['net_policy_error'], False)
        self.assertEqual(state['net_boot']['mode'], 'ncm')
        consumer = state['usb_network_contract']['boot_consumer']
        self.assertEqual(consumer['status'], 'present')
        self.assertEqual(consumer['source'], 'current_boot_image_init')
        self.assertEqual(len(consumer['init_sha256']), 64)
        self.assertIs(state['net_available'], True)

    def test_missing_boot_policy_consumer_makes_network_fields_readonly(self):
        self.fx.set_boot_init('#!/bin/sh\nexec switch_root /new_root /sbin/init\n')
        state = self.fx.helper_get()
        self.assertIs(state['net_available'], False)
        consumer = state['usb_network_contract']['boot_consumer']
        self.assertEqual(consumer['status'], 'missing')
        self.assertEqual(consumer['diagnostic'], 'usb_net_boot_consumer_missing')
        fields = state['usb_network_contract']['fields']
        for name in ('usb_net_mode', 'usb_net_scope', 'usb_net_auto'):
            self.assertEqual(fields[name]['access'], 'readonly')
            self.assertIs(fields[name]['readonly'], True)
            self.assertEqual(fields[name]['diagnostic'], 'usb_net_boot_consumer_missing')
        self.assertEqual(fields['usb_lan_auto']['access'], 'readonly')
        self.assertIn('lan_auto_requires_host_role', fields['usb_lan_auto']['diagnostic'])

        _result, dry = self.fx.run('dry-run', 'net', 'ecm', 'permanent', '1')
        self.assertIs(dry['ok'], False)
        self.assertEqual(dry['error'], 'usb_net_unavailable')
        self.assertEqual(dry['diagnostic'], 'usb_net_boot_consumer_missing')
        _result, write = self.fx.run('set-net', 'ecm', 'permanent', '1')
        self.assertIs(write['ok'], False)
        self.assertEqual(write['error'], 'usb_net_unavailable')
        self.assertEqual(self.fx.state()['calls'], [])

    def test_last_concatenated_boot_segment_init_overrides_earlier_consumer(self):
        self.fx.set_boot_init(CONSUMER_INIT, override='#!/bin/sh\necho plain init\n')
        state = self.fx.helper_get()
        consumer = state['usb_network_contract']['boot_consumer']
        self.assertEqual(consumer['status'], 'missing')
        self.assertEqual(
            state['usb_network_contract']['fields']['usb_net_mode']['access'],
            'readonly',
        )

    def test_unproven_boot_consumer_fails_closed_with_diagnostic(self):
        env = self.fx.env()
        env['NX302J_SCREEN_USB_NETWORK_BOOT_IMAGE'] = str(
            self.fx.root / 'missing-boot.img'
        )
        _result, state = self.fx.run('get', stdin=self.fx.get(), env=env)
        consumer = state['usb_network_contract']['boot_consumer']
        self.assertEqual(consumer['status'], 'unproven')
        self.assertIn('usb_net_boot_consumer_unproven:', consumer['diagnostic'])
        for name in ('usb_net_mode', 'usb_net_scope', 'usb_net_auto'):
            field = state['usb_network_contract']['fields'][name]
            self.assertEqual(field['access'], 'readonly')
            self.assertIn('usb_net_boot_consumer_unproven:', field['diagnostic'])
        self.assertIs(state['net_available'], False)

        self.fx.set_boot_bytes(b'X' * 4096)
        corrupt = self.fx.helper_get()
        self.assertEqual(corrupt['usb_network_contract']['boot_consumer']['status'], 'unproven')
        self.assertIn(
            'android_boot_magic_missing',
            corrupt['usb_network_contract']['boot_consumer']['diagnostic'],
        )

    def test_boot_consumer_does_not_freeze_lan_auto_host_capability(self):
        self.fx.set_boot_init('#!/bin/sh\n')
        self.fx.set_usb(role='host', net_available=0)
        state = self.fx.helper_get()
        self.assertEqual(
            state['usb_network_contract']['fields']['usb_lan_auto']['access'],
            'writable',
        )

    def test_single_mode_is_readonly_with_diagnostic(self):
        self.fx.set_kernel_config(['ncm'])
        state = self.fx.helper_get()
        mode = state['usb_network_contract']['fields']['usb_net_mode']
        self.assertEqual(mode['access'], 'readonly')
        self.assertIn('single_usb_network_mode', mode['diagnostic'])
        self.assertEqual(state['net_supported'], ['ncm'])
        self.assertEqual(state['usb_network_contract']['fields']['usb_net_auto']['access'], 'writable')

    def test_baseline_net_supported_overrides_kernel_probe(self):
        self.fx.set_usb(net_supported=['ncm', 'rndis'])
        state = self.fx.helper_get()
        self.assertEqual(state['net_supported'], ['ncm', 'rndis'])
        self.assertEqual(state['usb_network_contract']['fields']['usb_net_mode']['access'], 'writable')

    def test_host_role_makes_network_policy_readonly_but_lan_writable(self):
        self.fx.set_usb(role='host', net_available=0)
        state = self.fx.helper_get()
        fields = state['usb_network_contract']['fields']
        for name in ('usb_net_mode', 'usb_net_scope', 'usb_net_auto'):
            self.assertEqual(fields[name]['access'], 'readonly')
            self.assertIn('host_role', fields[name]['diagnostic'])
        self.assertEqual(fields['usb_lan_auto']['access'], 'writable')

    def test_enabled_lan_can_be_disabled_without_host_role(self):
        self.fx.set_usb(lan_auto=1)
        state = self.fx.helper_get()
        self.assertEqual(state['usb_network_contract']['fields']['usb_lan_auto']['access'], 'writable')

    def test_policy_inconsistency_fails_closed(self):
        self.fx.set_usb(net_policy_error=1)
        state = self.fx.helper_get()
        fields = state['usb_network_contract']['fields']
        for name in ('usb_net_mode', 'usb_net_scope', 'usb_net_auto'):
            self.assertEqual(fields[name]['access'], 'readonly')
            self.assertIn('policy_inconsistent', fields[name]['diagnostic'])

    def test_missing_or_failed_backend_marks_all_fields_unavailable(self):
        env = self.fx.env()
        env['NX302J_SCREEN_USB_NETWORK_BASE'] = str(self.fx.root / 'missing')
        result = subprocess.run(
            [sys.executable, str(HELPER), 'set-net', 'ecm', 'permanent', '1'],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload['error'], 'usb_net_unavailable')
        self.assertIn('device_usb_backend_missing', payload['diagnostic'])
        self.assertEqual(self.fx.state()['calls'], [])

        _result, state = self.fx.run('get', stdin='not-json')
        self.assertIs(state['ok'], False)
        for field in state['usb_network_contract']['fields'].values():
            self.assertEqual(field['access'], 'unavailable')
            self.assertTrue(field['diagnostic'])

    def test_dry_run_network_contract_does_not_write(self):
        result, payload = self.fx.run('dry-run', 'net', 'ecm', 'once', '1')
        self.assertEqual(result.returncode, 0)
        self.assertIs(payload['ok'], True)
        self.assertEqual(payload['dry_run'], 1)
        self.assertEqual(payload['would_write'], 1)
        self.assertEqual(payload['write_attempted'], 0)
        self.assertEqual(
            payload['expected_after'],
            {
                'net_mode': 'ecm',
                'net_scope': 'once',
                'net_auto': True,
                'net_next': 'ecm',
                'net_policy_error': False,
            },
        )
        state = self.fx.state()
        self.assertEqual(state['calls'], [])
        self.assertEqual(state['usb']['net_mode'], 'ncm')
        self.assertFalse(self.fx.lock.exists())

    def test_dry_run_rejects_readonly_and_invalid_values(self):
        _r, payload = self.fx.run('dry-run', 'net', 'ecm', 'permanent', '0')
        self.assertIs(payload['ok'], True)
        _r, invalid = self.fx.run('dry-run', 'net', 'ecm', 'forever', '0')
        self.assertIs(invalid['ok'], False)
        self.assertEqual(invalid['error'], 'usb_net_unavailable')
        self.assertIn('invalid_usb_network_request', invalid['diagnostic'])
        self.fx.set_usb(role='host')
        _r, host = self.fx.run('dry-run', 'net', 'ecm', 'permanent', '0')
        self.assertIs(host['ok'], False)
        self.assertIn('host_role', host['diagnostic'])
        self.assertEqual(self.fx.state()['calls'], [])

    def test_set_net_mode_contract_success_readback(self):
        _result, payload = self.fx.run('set-net', 'ecm', 'permanent', '0')
        self.assertIs(payload['ok'], True)
        self.assertEqual(payload['changed'], 1)
        self.assertEqual(payload['rolled_back'], 0)
        self.assertEqual(self.fx.state()['calls'], [['set-net', 'ecm', 'permanent', '0']])
        after = self.fx.helper_get()
        self.contracts.validate_success(
            'usb.usb_net_mode',
            {'id': 'usb_net_mode', 'value': 'ecm'},
            payload,
            after,
        )

    def test_set_net_scope_and_auto_contract_success(self):
        _result, scope = self.fx.run('set-net', 'ncm', 'once', '0')
        self.contracts.validate_success(
            'usb.usb_net_scope',
            {'id': 'usb_net_scope', 'value': 'once'},
            scope,
            self.fx.helper_get(),
        )
        _result, auto = self.fx.run('set-net', 'ncm', 'once', '1')
        self.contracts.validate_success(
            'usb.usb_net_auto',
            {'id': 'usb_net_auto', 'value': True},
            auto,
            self.fx.helper_get(),
        )
        self.assertEqual(self.fx.state()['usb']['net_next'], 'ncm')
        self.assertEqual(self.fx.state()['usb']['net_auto'], 1)

    def test_set_net_accepts_raw_role_get_without_enriched_net_boot(self):
        self.fx.update_state(fail='net-without-enriched-boot')
        _result, payload = self.fx.run('set-net', 'rndis', 'permanent', '1')
        self.assertIs(payload['ok'], True)
        self.assertEqual(payload['changed'], 1)
        self.assertEqual(payload['rolled_back'], 0)
        self.assertEqual(payload['net_mode'], 'rndis')
        self.assertEqual(payload['net_scope'], 'permanent')
        self.assertIs(payload['net_auto'], True)
        self.assertEqual(payload['net_next'], 'rndis')

    def test_set_net_same_tuple_is_noop(self):
        _result, payload = self.fx.run('set-net', 'ncm', 'permanent', '0')
        self.assertIs(payload['ok'], True)
        self.assertEqual(payload['changed'], 0)
        self.assertEqual(payload['write_attempted'], 0)
        self.assertEqual(self.fx.state()['calls'], [])

    def test_set_net_rejects_unavailable_and_readonly(self):
        self.fx.set_kernel_config(['ncm'])
        _result, unsupported = self.fx.run('set-net', 'ecm', 'permanent', '0')
        self.assertIs(unsupported['ok'], False)
        self.assertEqual(unsupported['error'], 'usb_net_unavailable')
        self.assertEqual(self.fx.state()['calls'], [])
        self.fx.set_kernel_config(['ncm', 'ecm', 'rndis'])
        self.fx.set_usb(role='host')
        _result, host = self.fx.run('set-net', 'ecm', 'permanent', '0')
        self.assertIs(host['ok'], False)
        self.assertEqual(host['error'], 'usb_net_unavailable')
        self.assertEqual(self.fx.state()['calls'], [])

    def test_set_net_write_failure_without_mutation(self):
        self.fx.update_state(fail='net-reject')
        _result, payload = self.fx.run('set-net', 'ecm', 'permanent', '0')
        self.assertIs(payload['ok'], False)
        self.assertEqual(payload['error'], 'usb_net_write_failed')
        self.assertEqual(payload['restored'], 1)
        self.assertEqual(payload['rolled_back'], 0)
        self.assertIn('Cannot save USB network policy', payload['diagnostic'])
        self.assertEqual(len(self.fx.state()['calls']), 1)

    def test_set_net_partial_failure_restores_whole_tuple(self):
        self.fx.update_state(fail='net-partial')
        before = self.fx.helper_get()
        _result, payload = self.fx.run('set-net', 'ecm', 'once', '1')
        self.assertIs(payload['ok'], False)
        self.assertEqual(payload['error'], 'usb_net_write_failed')
        self.assertEqual(payload['restored'], 1)
        self.assertEqual(payload['rolled_back'], 1)
        self.assertEqual(payload['rollback_failed'], 0)
        calls = self.fx.state()['calls']
        self.assertEqual(
            calls,
            [
                ['set-net', 'ecm', 'once', '1'],
                ['set-net', 'ncm', 'permanent', '0'],
            ],
        )
        after = self.fx.helper_get()
        self.contracts.validate_failure('usb.usb_net_auto', payload, before, after)

    def test_set_net_readback_mismatch_rolls_back(self):
        self.fx.update_state(fail='net-readback-mismatch')
        before = self.fx.helper_get()
        _result, payload = self.fx.run('set-net', 'ecm', 'once', '1')
        self.assertEqual(payload['error'], 'usb_net_readback_failed')
        self.assertEqual(payload['rolled_back'], 1)
        self.contracts.validate_failure(
            'usb.usb_net_mode', payload, before, self.fx.helper_get()
        )

    def test_set_net_boot_policy_mismatch_rolls_back(self):
        self.fx.update_state(fail='net-boot-mismatch')
        _result, payload = self.fx.run('set-net', 'ecm', 'permanent', '1')
        self.assertEqual(payload['error'], 'usb_net_readback_failed')
        self.assertEqual(payload['rolled_back'], 1)
        state = self.fx.state()['usb']
        self.assertEqual((state['net_mode'], state['net_auto'], state['net_next']), ('ncm', 0, 'ncm'))

    def test_set_net_rollback_failure_is_explicit(self):
        self.fx.update_state(fail='net-rollback-fail')
        _result, payload = self.fx.run('set-net', 'ecm', 'permanent', '0')
        self.assertEqual(payload['error'], 'usb_net_write_failed')
        self.assertEqual(payload['restored'], 0)
        self.assertEqual(payload['rollback_failed'], 1)
        self.assertIn('rollback_failed', payload['diagnostic'])
        self.assertEqual(self.fx.state()['usb']['net_mode'], 'ecm')

    def test_lan_auto_dry_run_readonly_and_host_writable(self):
        _r, readonly = self.fx.run('dry-run', 'lan-auto', '1')
        self.assertIs(readonly['ok'], False)
        self.assertEqual(readonly['error'], 'usb_lan_auto_unavailable')
        self.assertIn('lan_auto_requires_host_role', readonly['diagnostic'])
        self.fx.set_usb(role='host', net_available=0)
        result, allowed = self.fx.run('dry-run', 'lan-auto', '1')
        self.assertEqual(result.returncode, 0)
        self.assertIs(allowed['ok'], True)
        self.assertEqual(allowed['would_write'], 1)
        self.assertEqual(allowed['write_attempted'], 0)
        self.assertEqual(self.fx.state()['calls'], [])
        self.assertFalse(self.fx.lock.exists())

    def test_lan_auto_enable_in_host_contract_success(self):
        self.fx.set_usb(role='host', net_available=0)
        _r, payload = self.fx.run('set-lan-auto', '1')
        self.assertIs(payload['ok'], True)
        self.assertEqual(payload['changed'], 1)
        self.assertEqual(payload['bridge_unchanged'], 1)
        self.assertEqual(payload['bridge_before']['members'], ['usb0', 'wlan0'])
        after = self.fx.helper_get()
        self.contracts.validate_success(
            'usb.usb_lan_auto',
            {'id': 'usb_lan_auto', 'value': True},
            payload,
            after,
        )

    def test_lan_auto_enable_allows_new_bridge_member(self):
        self.fx.set_usb(role='host', net_available=0)
        self.fx.update_state(lan_add_member=True)
        _r, payload = self.fx.run('set-lan-auto', '1')
        self.assertIs(payload['ok'], True)
        self.assertEqual(payload['bridge_unchanged'], 0)
        self.assertEqual(payload['bridge_preserved'], 1)
        self.assertEqual(payload['bridge_added'], ['hostusb0'])
        self.assertEqual(payload['bridge_removed'], [])
        self.assertIn('bridge_members_added:hostusb0', payload['diagnostic'])
        self.contracts.validate_success(
            'usb.usb_lan_auto',
            {'id': 'usb_lan_auto', 'value': True},
            payload,
            self.fx.helper_get(),
        )

    def test_lan_auto_disable_rejects_new_bridge_member_and_reports_it(self):
        self.fx.set_usb(lan_auto=1)
        self.fx.update_state(lan_add_member_on_disable=True)
        before = self.fx.helper_get()
        _r, payload = self.fx.run('set-lan-auto', '0')
        self.assertIs(payload['ok'], False)
        self.assertEqual(payload['error'], 'usb_lan_auto_readback_failed')
        self.assertIn('bridge_membership', payload['diagnostic'])
        self.assertEqual(payload['bridge_added'], ['hostusb0'])
        self.assertEqual(payload['bridge_removed'], [])
        self.assertEqual(payload['rolled_back'], 1)
        self.contracts.validate_failure(
            'usb.usb_lan_auto', payload, before, self.fx.helper_get()
        )

    def test_lan_auto_disable_when_enabled_in_device_role(self):
        self.fx.set_usb(lan_auto=1)
        _r, payload = self.fx.run('set-lan-auto', '0')
        self.assertIs(payload['ok'], True)
        self.assertEqual(self.fx.state()['usb']['lan_auto'], 0)

    def test_lan_auto_readonly_rejected_before_backend(self):
        _r, payload = self.fx.run('set-lan-auto', '1')
        self.assertEqual(payload['error'], 'usb_lan_auto_unavailable')
        self.assertEqual(self.fx.state()['calls'], [])

    def test_lan_auto_reject_and_partial_restore(self):
        self.fx.set_usb(role='host', net_available=0)
        self.fx.update_state(fail='lan-reject')
        _r, rejected = self.fx.run('set-lan-auto', '1')
        self.assertEqual(rejected['error'], 'usb_lan_auto_write_failed')
        self.assertEqual(rejected['restored'], 1)
        self.assertEqual(rejected['rolled_back'], 0)
        self.assertEqual(len(self.fx.state()['calls']), 1)

        self.fx.set_usb(role='host', net_available=0, net_mode='ncm')
        self.fx.update_state(fail='lan-partial')
        before = self.fx.helper_get()
        _r, partial = self.fx.run('set-lan-auto', '1')
        self.assertEqual(partial['error'], 'usb_lan_auto_write_failed')
        self.assertEqual(partial['restored'], 1)
        self.assertEqual(partial['rolled_back'], 1)
        self.assertEqual(len(self.fx.state()['calls']), 2)
        self.contracts.validate_failure(
            'usb.usb_lan_auto', partial, before, self.fx.helper_get()
        )

    def test_lan_auto_readback_failure_and_rollback_failure(self):
        self.fx.set_usb(role='host', net_available=0)
        self.fx.update_state(fail='lan-readback-mismatch')
        _r, mismatch = self.fx.run('set-lan-auto', '1')
        self.assertEqual(mismatch['error'], 'usb_lan_auto_readback_failed')
        self.assertIn('lan_auto', mismatch['diagnostic'])

        self.fx.set_usb(role='host', net_available=0, net_mode='ncm')
        self.fx.update_state(fail='lan-rollback-fail')
        _r, failed = self.fx.run('set-lan-auto', '1')
        self.assertEqual(failed['error'], 'usb_lan_auto_write_failed')
        self.assertEqual(failed['rollback_failed'], 1)
        self.assertIn('rollback_failed', failed['diagnostic'])

    def test_wrapper_routes_get_dryrun_writes_and_delegates_unknown(self):
        shell = shell_path()
        if not shell:
            self.skipTest('POSIX sh unavailable')
        fake_sh = self.fx.root / 'fake-device-usb'
        fake_sh.write_text(
            '#!/bin/sh\nexec "$FAKE_PYTHON" "$FAKE_PY" "$@"\n',
            encoding='utf-8',
            newline='\n',
        )
        fake_sh.chmod(fake_sh.stat().st_mode | stat.S_IXUSR)
        env = self.fx.env()
        env.update(
            {
                'NX302J_SCREEN_USB_NETWORK_DASH': str(self.fx.root).replace('\\', '/'),
                'NX302J_SCREEN_USB_NETWORK_BASE': str(fake_sh).replace('\\', '/'),
                'NX302J_SCREEN_USB_NETWORK_HELPER': str(HELPER).replace('\\', '/'),
                'NX302J_SCREEN_USB_NETWORK_PYTHON': Path(sys.executable).as_posix(),
                'NX302J_SCREEN_USB_NETWORK_SHELL': str(shell).replace('\\', '/'),
                'FAKE_PY': str(self.fx.fake).replace('\\', '/'),
                'FAKE_PYTHON': Path(sys.executable).as_posix(),
            }
        )
        wrapper_posix = str(WRAPPER).replace('\\', '/')

        def wrapped(*args):
            result = subprocess.run(
                [shell, wrapper_posix, *args],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )
            return result, json.loads(result.stdout)

        _r, state = wrapped('get')
        self.assertEqual(
            state['usb_network_contract']['fields']['usb_net_auto']['access'],
            'writable',
        )
        _r, dry = wrapped('dry-run', 'net', 'ecm', 'permanent', '0')
        self.assertIs(dry['ok'], True)
        self.assertEqual(dry['would_write'], 1)
        _r, changed = wrapped('set-net', 'ecm', 'permanent', '0')
        self.assertIs(changed['ok'], True)
        _r, delegated = wrapped('net-list')
        self.assertEqual(delegated['delegated'], ['net-list'])
        self.assertEqual(
            self.fx.state()['calls'],
            [['set-net', 'ecm', 'permanent', '0'], ['net-list']],
        )


class GeneratorTest(unittest.TestCase):
    def setUp(self):
        self.tmp_parent = HERE / '.tmp-tests'
        self.tmp_parent.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix='root-', dir=str(self.tmp_parent)))
        (self.root / 'etc/e5').mkdir(parents=True)
        (self.root / 'etc/e5/device-profile').write_text('nx302j\n', encoding='utf-8')
        device = self.root / 'usr/libexec/unisoc-modem/device-usb'
        device.parent.mkdir(parents=True)
        shutil.copyfile(LIVE_DEVICE_USB, device)
        screen = self.root / 'usr/share/e5-infoscreen/settings.uc'
        screen.parent.mkdir(parents=True)
        shutil.copyfile(BASE_SETTINGS, screen)
        dash = self.root / 'usr/libexec/rpcd/mu300dash'
        dash.parent.mkdir(parents=True)
        dash.write_text('# sentinel mu300dash\n', encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        try:
            self.tmp_parent.rmdir()
        except OSError:
            pass

    def run_generator(self, *args):
        return subprocess.run(
            [sys.executable, '-B', str(GENERATOR), '--root', str(self.root), *args],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def test_stage_patch_idempotence_and_no_rpc_edit(self):
        before_dash = (self.root / 'usr/libexec/rpcd/mu300dash').read_bytes()
        before_screen = (self.root / 'usr/share/e5-infoscreen/settings.uc').read_bytes()
        check = self.run_generator('--check')
        self.assertEqual(check.returncode, 2)
        self.assertEqual(len(json.loads(check.stdout)['pending']), 4)

        first = self.run_generator()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(len(json.loads(first.stdout)['changed']), 4)
        base = self.root / 'usr/libexec/unisoc-modem/device-usb.nx302j-network-base'
        self.assertEqual(base.read_bytes(), LIVE_DEVICE_USB.read_bytes())
        wrapper = self.root / 'usr/libexec/unisoc-modem/device-usb'
        self.assertIn(b'NX302J_SCREEN_USB_NETWORK_WRAPPER_V1', wrapper.read_bytes())
        helper = self.root / 'usr/libexec/unisoc-modem/screen-usb-network'
        self.assertIn(b'NX302J_SCREEN_USB_NETWORK_V1', helper.read_bytes())
        screen = (self.root / 'usr/share/e5-infoscreen/settings.uc').read_text(encoding='utf-8')
        self.assertNotEqual(screen.encode('utf-8'), before_screen)
        self.assertIn('NX302J_SCREEN_USB_NETWORK_UI_V1', screen)
        for label in (
            'USB 网络模式选择',
            'USB 网络作用范围',
            '自动网络模式',
            'USB LAN 自动管理',
        ):
            self.assertIn(label, screen)
        self.assertIn('nxUsbNetworkAccess(s, \'usb_net_mode\')', screen)
        self.assertNotIn("type:s.net_available ? 'choice' : 'info'", screen)
        self.assertEqual(
            (self.root / 'usr/libexec/rpcd/mu300dash').read_bytes(),
            before_dash,
        )

        second_check = self.run_generator('--check')
        self.assertEqual(second_check.returncode, 0, second_check.stdout + second_check.stderr)
        second = self.run_generator()
        self.assertEqual(second.returncode, 0)
        self.assertEqual(json.loads(second.stdout)['changed'], [])

    def test_accepts_existing_screen_usb_role_wrapper_as_base(self):
        device = self.root / 'usr/libexec/unisoc-modem/device-usb'
        shutil.copyfile(ROLE_WRAPPER, device)
        result = self.run_generator()
        self.assertEqual(result.returncode, 0, result.stderr)
        base = self.root / 'usr/libexec/unisoc-modem/device-usb.nx302j-network-base'
        self.assertEqual(base.read_bytes(), ROLE_WRAPPER.read_bytes())
        wrapper = (self.root / 'usr/libexec/unisoc-modem/device-usb').read_text(encoding='utf-8')
        self.assertIn('NX302J_SCREEN_USB_NETWORK_WRAPPER_V1', wrapper)

    def test_wrapper_consumes_once_policy_only_after_actual_gadget_match(self):
        text = WRAPPER.read_text(encoding='utf-8')
        self.assertIn('consume_once()', text)
        self.assertIn("get unisoc_modem.usb.net_auto", text)
        self.assertIn("get unisoc_modem.usb.net_scope", text)
        self.assertIn("@.net_current", text)
        self.assertIn('[ "$current" = "$mode" ]', text)
        self.assertIn('uci -q set unisoc_modem.usb.net_auto=0', text)
        self.assertIn('boot_raw=', text)
        self.assertIn('policy restored', text)
        self.assertIn('    boot)', text)

    def test_unknown_source_refused_without_changes(self):
        device = self.root / 'usr/libexec/unisoc-modem/device-usb'
        original = b'#!/bin/sh\necho unknown\n'
        device.write_bytes(original)
        screen = self.root / 'usr/share/e5-infoscreen/settings.uc'
        before_screen = screen.read_bytes()
        result = self.run_generator()
        self.assertEqual(result.returncode, 2)
        self.assertIn('unknown device-usb source sha256', result.stderr)
        self.assertEqual(device.read_bytes(), original)
        self.assertFalse(
            (self.root / 'usr/libexec/unisoc-modem/device-usb.nx302j-network-base').exists()
        )
        self.assertEqual(screen.read_bytes(), before_screen)

    def test_unknown_saved_base_refused(self):
        base = self.root / 'usr/libexec/unisoc-modem/device-usb.nx302j-network-base'
        base.write_text('unknown saved base\n', encoding='utf-8')
        result = self.run_generator()
        self.assertEqual(result.returncode, 2)
        self.assertIn('unknown saved device-usb network base sha256', result.stderr)

    def test_non_nx302j_profile_and_crlf_settings_rejected_or_normalized(self):
        screen = self.root / 'usr/share/e5-infoscreen/settings.uc'
        text = screen.read_bytes().replace(b'\r\n', b'\n').decode('utf-8')
        screen.write_bytes(text.replace('\n', '\r\n').encode('utf-8'))
        ok = self.run_generator()
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertNotIn(b'\r\n', screen.read_bytes())
        (self.root / 'etc/e5/device-profile').write_text('other\n', encoding='utf-8')
        refused = self.run_generator()
        self.assertEqual(refused.returncode, 2)
        self.assertIn('not an nx302j', refused.stderr)


if __name__ == '__main__':
    unittest.main()
