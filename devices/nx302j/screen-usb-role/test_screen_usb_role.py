#!/usr/bin/env python3
"""Offline fixtures for the NX302J screen USB role contract."""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[3]
HELPER = HERE / 'screen-usb-role'
WRAPPER = HERE / 'device-usb-wrapper.sh'
GENERATOR = HERE / 'generate.py'
USB_COMPAT_GENERATOR = HERE.parent / 'usb-compat' / 'generate.py'
MU300_DASH = (
    WORKSPACE
    / 'mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/rpcd/mu300dash'
)
DEVICE_USB = (
    WORKSPACE
    / 'mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/device-usb'
)
SH = shutil.which('sh')
if not SH and os.name == 'nt':
    for candidate in (
        Path(r'C:\Program Files\Git\bin\sh.exe'),
        Path(r'C:\Program Files\Git\usr\bin\sh.exe'),
    ):
        if candidate.is_file():
            SH = str(candidate)
            break

HELPER_NS = runpy.run_path(str(HELPER))
Controller = HELPER_NS['Controller']
GENERATOR_NS = runpy.run_path(str(GENERATOR))

POLICY = (
    '/sys/bus/platform/devices/'
    '64400000.spi:pmic@0:typec@380/usb_role_policy'
)
PMIC_DIR = POLICY.rsplit('/', 1)[0]
PMIC_DIR_LOCAL = '64400000.spi_pmic@0_typec@380'
POLICY_REAL = (
    '/sys/devices/platform/soc/soc:aon/64400000.spi/spi_master/'
    'spi4/spi4.0/64400000.spi:pmic@0:typec@380/usb_role_policy'
)
ROLE_REAL = POLICY_REAL.rsplit('/', 1)[0] + '/usb_role'


class MemoryUci:
    def __init__(self, role_auto: str = '0') -> None:
        self.values = {'role_auto': role_auto}
        self.available = True
        self.unsaved: list[str] = []
        self.calls: list[tuple[str, str]] = []
        self.fail_set_once = False
        self.fail_get = False

    def get(self, key: str) -> str:
        self.calls.append(('get', key))
        if self.fail_get:
            raise HELPER_NS['ContractError']('persistent_state_unavailable')
        return self.values.get(key, '')

    def changes(self) -> list[str]:
        self.calls.append(('changes', 'unisoc_modem'))
        return list(self.unsaved)

    def set_commit(self, key: str, value: str) -> None:
        self.calls.append(('set_commit', f'{key}={value}'))
        self.values[key] = value
        if self.fail_set_once:
            self.fail_set_once = False
            raise HELPER_NS['ContractError']('persistent_state_commit_failed')


class ScriptedWriter:
    def __init__(self, outcomes: list[str]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, path: Path, value: str) -> bool:
        outcome = self.outcomes.pop(0) if self.outcomes else 'ok'
        self.calls.append((str(path), value))
        if outcome == 'fail':
            return False
        if outcome == 'mismatch':
            path.write_text('device\n', encoding='utf-8')
            return True
        path.write_text(value + '\n', encoding='utf-8')
        return outcome != 'mutate_then_fail'


class Fixture:
    def __init__(self, *, role_auto: str = '0', host_sink: str | None = None) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix='nx302j-screen-usb-role-')
        self.root = Path(self.temp.name)
        self.sys = self.root / 'sys'
        self.config = self.sys / 'kernel/config/usb_gadget'
        self.policy = (
            self.sys
            / 'bus/platform/devices'
            / PMIC_DIR_LOCAL
            / 'usb_role_policy'
        )
        self.status = self.policy.with_name('usb_role')
        self.sink = self.policy.with_name('usb_host_sink_supported')
        self.policy.parent.mkdir(parents=True)
        self.policy.write_text('auto\n', encoding='utf-8')
        self.policy.chmod(0o644)
        self.status.write_text('device\n', encoding='utf-8')
        self.status.chmod(0o444)
        if host_sink is not None:
            self.sink.write_text(host_sink + '\n', encoding='utf-8')
        self.realpaths = {
            str(self.policy): POLICY_REAL,
            str(self.status): ROLE_REAL,
            str(self.sys / 'devices'): '/sys/devices',
        }
        self.uci = MemoryUci(role_auto)
        self.writer = ScriptedWriter([])
        self._make_ncm()

    def _make_ncm(self) -> None:
        gadget = self.config / 'linux'
        (gadget / 'configs/c.1').mkdir(parents=True)
        (gadget / 'functions/ncm.usb0').mkdir(parents=True)
        (gadget / 'functions/acm.GS0').mkdir(parents=True)
        (gadget / 'UDC').write_text('25100000.dwc3\n', encoding='utf-8')
        (gadget / 'configs/c.1/f1').write_text(
            'ncm.usb0\n', encoding='utf-8'
        )
        (gadget / 'configs/c.1/f2').write_text(
            'acm.GS0\n', encoding='utf-8'
        )
        (gadget / 'functions/ncm.usb0/ifname').write_text('usb0\n', encoding='utf-8')
        (gadget / 'functions/ncm.usb0/dev_addr').write_text(
            '02:50:f6:bb:77:01\n', encoding='utf-8'
        )
        (gadget / 'functions/ncm.usb0/host_addr').write_text(
            '02:50:f6:bb:77:02\n', encoding='utf-8'
        )

    def controller(self, writer: ScriptedWriter | None = None) -> object:
        return Controller(
            sys_root=self.sys,
            config_root=self.config,
            lock_path=self.root / 'run/screen-usb-role.lock',
            uci=self.uci,
            realpaths=self.realpaths,
            access={str(self.policy): True},
            policy_writer=writer or self.writer,
        )

    def ncm_snapshot(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.config).as_posix(): path.read_bytes()
            for path in sorted(self.config.rglob('*'))
            if path.is_file()
        }

    def close(self) -> None:
        self.temp.cleanup()


class ContractTests(unittest.TestCase):
    def fixture(self, **kwargs) -> Fixture:
        fixture = Fixture(**kwargs)
        self.addCleanup(fixture.close)
        return fixture

    def test_capability_reports_pmic_host_and_persistent_intent(self):
        fixture = self.fixture()
        state = fixture.controller().state({'ok': 1, 'net_current': 'ncm'})
        self.assertEqual(state['role'], 'device')
        self.assertEqual(state['policy'], 'auto')
        self.assertEqual(state['role_supported'], ['auto', 'device', 'host'])
        self.assertEqual(state['host_supported'], 1)
        self.assertEqual(state['usb_host_boot_supported'], 1)
        self.assertEqual(state['host_sink_supported'], 0)
        self.assertEqual(state['net_current'], 'ncm')
        self.assertEqual(state['role_contract']['version'], 2)
        self.assertEqual(state['role_contract']['ncm_unchanged'], 1)
        self.assertEqual(fixture.writer.calls, [])

    def test_host_sink_requires_explicit_supported_one(self):
        fixture = self.fixture(host_sink='1')
        state = fixture.controller().state()
        self.assertEqual(
            state['role_supported'],
            ['auto', 'device', 'host', 'host-sink'],
        )
        self.assertEqual(state['host_sink_supported'], 1)

        result = fixture.controller().set_role('host-sink', '0')
        self.assertEqual(result['ok'], 1)
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'host-sink')

        unsupported = self.fixture(host_sink='0')
        self.assertNotIn(
            'host-sink', unsupported.controller().state()['role_supported']
        )
        result = unsupported.controller().set_role('host-sink', '0')
        self.assertEqual(result['ok'], 0)
        self.assertEqual(result['error'], 'usb_role_unsupported')
        self.assertEqual(unsupported.writer.calls, [])

    def test_set_role_writes_policy_and_persistent_host_intent(self):
        fixture = self.fixture()
        before = fixture.ncm_snapshot()
        result = fixture.controller().set_role('host', '1')
        self.assertEqual(result['ok'], 1, result)
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'host')
        self.assertEqual(fixture.uci.values['role_auto'], '1')
        self.assertEqual(result['readback'], 'host')
        self.assertEqual(result['readback_boot_host'], 1)
        self.assertEqual(result['ncm_preserved'], 1)
        self.assertEqual(fixture.ncm_snapshot(), before)

    def test_write_failure_mismatch_and_rollback_results(self):
        fixture = self.fixture()
        failed = fixture.controller(ScriptedWriter(['fail'])).set_role('host', '0')
        self.assertEqual(failed['ok'], 0)
        self.assertEqual(failed['error'], 'usb_role_write_failed')
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'auto')

        mismatch = fixture.controller(ScriptedWriter(['mismatch', 'ok'])).set_role(
            'host', '0'
        )
        self.assertEqual(mismatch['ok'], 0)
        self.assertIn('usb_role_readback_mismatch', mismatch['error'])
        self.assertEqual(mismatch['rolled_back'], 1)
        self.assertEqual(mismatch['restored'], 1)
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'auto')

        rollback_failed = fixture.controller(
            ScriptedWriter(['mismatch', 'fail'])
        ).set_role('host', '0')
        self.assertEqual(rollback_failed['ok'], 0)
        self.assertEqual(rollback_failed['rollback_failed'], 1)
        self.assertEqual(rollback_failed['restored'], 0)
        self.assertIn('policy_rollback_failed', rollback_failed['error'])

    def test_persistent_write_failure_rolls_back_policy_and_intent(self):
        fixture = self.fixture()
        fixture.uci.fail_set_once = True
        result = fixture.controller().set_role('host', '1')
        self.assertEqual(result['ok'], 0)
        self.assertIn('persistent_state_commit_failed', result['error'])
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'auto')
        self.assertEqual(fixture.uci.values['role_auto'], '0')
        self.assertEqual(result['restored'], 1)
        self.assertGreaterEqual(result['rolled_back'], 1)

    def test_reboot_intent_reapplies_host_then_auto_without_ncm_changes(self):
        fixture = self.fixture()
        self.assertEqual(fixture.controller().set_role('host', '1')['ok'], 1)
        fixture.policy.write_text('auto\n', encoding='utf-8')
        before = fixture.ncm_snapshot()
        boot = fixture.controller().boot()
        self.assertEqual(boot['ok'], 1, boot)
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'host')
        self.assertEqual(fixture.uci.values['role_auto'], '1')
        self.assertEqual(fixture.ncm_snapshot(), before)

        self.assertEqual(fixture.controller().set_role('auto', '0')['ok'], 1)
        fixture.policy.write_text('host\n', encoding='utf-8')
        boot = fixture.controller().boot()
        self.assertEqual(boot['ok'], 1, boot)
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'auto')
        self.assertEqual(fixture.uci.values['role_auto'], '0')
        self.assertEqual(fixture.ncm_snapshot(), before)

    def test_boot_readback_failure_rolls_back(self):
        fixture = self.fixture(role_auto='1')
        result = fixture.controller(
            ScriptedWriter(['mismatch', 'ok'])
        ).boot()
        self.assertEqual(result['ok'], 0)
        self.assertIn('usb_role_readback_mismatch', result['error'])
        self.assertEqual(result['rolled_back'], 1)
        self.assertEqual(fixture.policy.read_text(encoding='utf-8').strip(), 'auto')

    def test_validation_rejects_injection_and_persistent_host_sink(self):
        fixture = self.fixture(host_sink='1')
        controller = fixture.controller()
        cases = [
            ('host; reboot', '0', 'invalid_usb_role'),
            ('AUTO', '0', 'invalid_usb_role'),
            ('host', 'yes', 'invalid_boot_host_value'),
            ('auto', '1', 'persistent_host_requires_host_role'),
            ('host-sink', '1', 'host_sink_cannot_be_persistent'),
        ]
        for role, auto, error in cases:
            result = controller.set_role(role, auto)
            self.assertEqual(result['ok'], 0, (role, auto))
            self.assertEqual(result['error'], error)
        self.assertEqual(fixture.writer.calls, [])

    def test_unsaved_uci_changes_block_all_writes(self):
        fixture = self.fixture()
        fixture.uci.unsaved = ['unisoc_modem.usb.net_mode=ecm']
        result = fixture.controller().set_role('host', '0')
        self.assertEqual(result['ok'], 0)
        self.assertEqual(result['error'], 'persistent_state_has_unsaved_changes')
        self.assertEqual(fixture.writer.calls, [])


def write(root: Path, relative: str, data: bytes | str, mode: int | None = None) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding='utf-8', newline='\n')
    else:
        path.write_bytes(data)
    if mode is not None and os.name != 'nt':
        path.chmod(mode)
    return path


def make_generation_root() -> Path:
    temp = Path(tempfile.mkdtemp(prefix='nx302j-screen-usb-role-generate-'))
    write(temp, 'etc/e5/device-profile', 'nx302j\n')
    write(
        temp,
        'usr/libexec/unisoc-modem/device-usb',
        DEVICE_USB.read_bytes(),
        0o755,
    )
    v3 = runpy.run_path(str(USB_COMPAT_GENERATOR))
    dash, _info = v3['patch_script'](MU300_DASH.read_bytes(), 'mu300dash')
    write(temp, 'usr/libexec/rpcd/mu300dash', dash, 0o755)
    write(
        temp,
        'usr/share/e5-infoscreen/settings.uc',
        "const usb_cat = {\n"
        + GENERATOR_NS['OLD_SCREEN_ITEM']
        + "\n};\n",
        0o644,
    )
    return temp


class GeneratorTests(unittest.TestCase):
    def test_generator_installs_wrapper_and_patches_v3_screen_contract(self):
        root = make_generation_root()
        self.addCleanup(shutil.rmtree, root, True)
        pending = GENERATOR_NS['check'](root)
        self.assertEqual(len(pending), 5)
        changed = GENERATOR_NS['stage'](root)
        self.assertEqual(len(changed), 5)
        wrapper = (root / 'usr/libexec/unisoc-modem/device-usb').read_text(
            encoding='utf-8'
        )
        base = (root / 'usr/libexec/unisoc-modem/device-usb.nx302j-base').read_text(
            encoding='utf-8'
        )
        dash = (root / 'usr/libexec/rpcd/mu300dash').read_text(encoding='utf-8')
        screen = (root / 'usr/share/e5-infoscreen/settings.uc').read_text(
            encoding='utf-8'
        )
        self.assertIn('NX302J_SCREEN_USB_ROLE_WRAPPER_V1', wrapper)
        self.assertIn(
            GENERATOR_NS['sha256'](base.replace('\r\n', '\n').encode('utf-8')),
            GENERATOR_NS['KNOWN_DEVICE_USB'],
        )
        self.assertIn('NX302J_SCREEN_USB_ROLE_MU300DASH_V1', dash)
        self.assertIn('NX302J_SCREEN_USB_ROLE_SETTINGS_V1', screen)
        self.assertIn('s.usb_host_boot_supported', screen)
        self.assertEqual(GENERATOR_NS['check'](root), ())
        self.assertEqual(GENERATOR_NS['stage'](root), ())

    def test_generator_rejects_unknown_backend_without_changes(self):
        root = make_generation_root()
        self.addCleanup(shutil.rmtree, root, True)
        path = root / 'usr/libexec/unisoc-modem/device-usb'
        path.write_text('unknown-backend\n', encoding='utf-8')
        with self.assertRaises(GENERATOR_NS['GenerationError']):
            GENERATOR_NS['stage'](root)
        self.assertFalse(
            (root / 'usr/libexec/unisoc-modem/device-usb.nx302j-base').exists()
        )


class WrapperTests(unittest.TestCase):
    def test_wrapper_routes_get_set_role_boot_and_other_commands(self):
        if not SH:
            self.skipTest('POSIX sh is unavailable')
        with tempfile.TemporaryDirectory(prefix='nx302j-screen-usb-role-wrapper-') as tmp:
            root = Path(tmp)
            log = root / 'calls.log'
            base = write(
                root,
                'base',
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$*\" >> '{log.as_posix()}'\n"
                "case ${1:-} in\n"
                " get) printf '{\"ok\":1,\"role\":\"device\"}\\n' ;;\n"
                " *) : ;;\n"
                "esac\n",
                0o755,
            )
            helper = write(
                root,
                'helper',
                "case ${1:-} in\n"
                "get) printf 'G:'; cat ;;\n"
                "intent) printf '1\\n' ;;\n"
                "boot) printf '{\"ok\":1}\\n' ;;\n"
                "set-role) printf 'S:%s\\n' \"$*\" ;;\n"
                "esac\n",
                0o755,
            )
            env = os.environ.copy()
            env.update(
                {
                    'NX302J_SCREEN_USB_ROLE_BASE': base.as_posix(),
                    'NX302J_SCREEN_USB_ROLE_HELPER': helper.as_posix(),
                    'NX302J_SCREEN_USB_ROLE_PYTHON': SH,
                }
            )

            def invoke(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [SH, WRAPPER.as_posix(), *args],
                    text=True,
                    capture_output=True,
                    env=env,
                    timeout=10,
                    check=False,
                )

            self.assertEqual(invoke('get').stdout, 'G:{"ok":1,"role":"device"}')
            self.assertEqual(invoke('set-role', 'host', '1').stdout, 'S:set-role host 1\n')
            self.assertEqual(invoke('boot').stdout, '{"ok":1}\n')
            self.assertEqual(invoke('net-list').returncode, 0)
            calls = log.read_text(encoding='utf-8').splitlines()
            self.assertEqual(calls, ['get', 'net-sync', 'net-list'])


if __name__ == '__main__':
    unittest.main()
